"""With the runtime fabric on, gatewayd is up before the first chat asks for it.

The boot starts the process beside its rewrite of the agent files, and the broker's start
hands it the finished list of servers (``slack.mcp_broker_early_fabric``). These tests run
the gateway's own boot task over real agent files, a real approval store and real managers.
Only the gatewayd process is played, except in the last two, which start a real one.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import shlex
import sys
import threading
from collections.abc import AsyncIterator, Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fake_pool_mcp_server import recorded
from mcp_http_front_helpers import hold, release
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    toggle_home_fixture,
)

from kiro_crew import agent
from kiro_crew.config.integration_sections import McpGatewayConfig
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.env import pinned_gateway_spec_path
from kiro_crew.mcp_gateway import gatewayd, http_front, http_listener, http_rule, http_session
from kiro_crew.mcp_gateway import launch_approval as la
from kiro_crew.mcp_gateway import live_manager
from kiro_crew.mcp_gateway import manager as manager_mod
from kiro_crew.mcp_gateway import overlay_prune, owned_targets, rewriter, target_replace, transport
from kiro_crew.mcp_gateway.hashing import GATEWAY_PATH_ENV, gateway_path
from kiro_crew.mcp_gateway.launch_resolve import rewrite_kwargs
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

#: Opts this module out of the conftest fixtures that approve every launch and turn
#: auto-share off.
ENFORCE_LAUNCH_APPROVAL = True
AUTO_SHARE = True

_PORT = 4321
_LATER = http_listener.SERVERS_LATER_ENV
_FAKE_SERVER = str(Path(__file__).with_name("fake_pool_mcp_server.py"))


def _targets(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if la.target_env_stem(k)}


def _named(targets: dict[str, str]) -> set[str]:
    """``SERVER args`` of each target that is not one of Kiro Crew's own servers."""
    named = {f"{la.target_env_stem(k)} {' '.join(shlex.split(v)[1:])}" for k, v in targets.items()}
    return {name.strip() for name in named if not name.startswith("KIROCREW_")}


def _without_the_shells_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    """This run's shell may have targets, and a gateway that inherits one starts none early."""
    for name in [name for name in os.environ if la.target_env_stem(name)]:
        monkeypatch.delenv(name)


class _Process:
    """A gatewayd process: the servers it may start, and whether it still runs."""

    pid = UNALLOCATABLE_PID

    def __init__(self, env: dict[str, str]) -> None:
        self.returncode: int | None = None
        self.env = dict(env)
        self.servers = _targets(env)


class _Boot:
    """One data home and its gateway's start."""

    def __init__(self, tmp_path: Path, agents: Path) -> None:
        self.tmp, self.agents = tmp_path, agents
        self.task: asyncio.Task[None] | None = None
        #: Whether the boot's own pass is left to the declaration watch's first poll.
        self.left_to_the_watch: bool | None = None
        #: The manager the early start built, and the one the broker's own start did.
        self.early_manager: GatewayManager | None = None
        self.brokers_manager: GatewayManager | None = None
        #: Every process started, in order.
        self.processes: list[_Process] = []
        #: How the next starts end; each one after them starts a process.
        self.starts: list[str] = []
        #: Every port a process was told once it was up.
        self.ports: list[int] = []
        #: Every list of servers a process was sent, and what it answers to one.
        self.lists: list[dict[str, Any]] = []
        self.answers: Callable[[GatewayManager], dict[str, Any] | None] = lambda _manager: {
            "type": "targets-replaced",
            "complete": True,
        }
        #: The steps reached so far, the one that waits there, and what lets it go on.
        self.steps: list[str] = []
        self.held = ""
        self.go = threading.Event()
        #: The steps a thread is in at this moment.
        self.threads: list[str] = []
        #: The step that waited in vain: something waited for it that must not.
        self.stuck = ""

    def configure(self, **settings: Any) -> None:
        section = {"stub_overrides": {"srv": True, "two": True}, **settings}
        (self.tmp / "config.json").write_text(json.dumps({"mcp_gateway": section}))

    def declare(self, **servers: Any) -> None:
        """The agent file, with one entry per server: its args, or the whole entry."""
        entries = {
            name: entry if isinstance(entry, dict) else {"command": _APPROVED_CMD, "args": entry}
            for name, entry in servers.items()
        }
        (self.agents / "a.json").write_text(
            json.dumps({"name": "a", "tools": ["*"], "mcpServers": entries})
        )

    def step(self, name: str, work: Callable[[], Any] = lambda: None) -> Any:
        """A step of the boot that runs on a thread, and the *work* it does there."""
        self.steps.append(name)
        self.threads.append(name)
        try:
            if name == self.held and not self.go.wait(FALLBACK_TIMEOUT_SECS):
                self.stuck = name
            return work()
        finally:
            self.threads.remove(name)

    async def astep(self, name: str) -> None:
        self.steps.append(name)
        if name == self.held:
            try:
                await async_wait_until(self.go.is_set)
            except AssertionError:
                self.stuck = name
                raise

    async def reaches(self, name: str) -> None:
        await async_wait_until(lambda: name in self.steps, describe=lambda: self.steps)

    async def early_is_up(self, orch: Any) -> None:
        """The early start has ended, whatever step the boot's own pass waits at."""
        await async_wait_until(lambda: getattr(orch, "_mcp_gateway_early", None))
        assert await finished(asyncio.shield(orch._mcp_gateway_early.started), "the early start")

    def orchestrator(self) -> Any:
        cfg = KiroCrewConfig.load()
        with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
            orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
        orch.sessions = None
        orch.dashboard_state = SimpleNamespace(_listener_bound_port=_PORT)

        async def watch(*, pending: bool, baseline: Any) -> None:
            self.left_to_the_watch = pending

        orch._watch_mcp_declarations = watch
        return orch

    @contextlib.asynccontextmanager
    async def start(self, orch: Any = None) -> AsyncIterator[Any]:
        """The boot's task runs; the gateway stops at the end and leaves no process."""
        orch = orch or self.orchestrator()
        self.task = orch._mcp_auto_share_task = asyncio.create_task(orch._auto_share_mcp_servers())
        try:
            yield orch
        finally:
            self.go.set()
            await finished(orch._stop_mcp_broker_for_exit(), "the gateway's stop")
            # A stop does not wait for a step's thread, which then ends in this test.
            await async_wait_until(lambda: not self.threads, describe=lambda: self.threads)
            tasks = list(orch._background_tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        assert self.alive() == [] and self.stuck == ""

    async def done(self) -> None:
        self.go.set()
        await finished(self.task, "the boot's task")

    def alive(self) -> list[_Process]:
        return [process for process in self.processes if process.returncode is None]

    def serving(self) -> set[str]:
        """The agent file's servers, with their args, that the one running process starts."""
        (process,) = self.alive()
        return _named(process.servers)


def _play(boot: _Boot) -> type[GatewayManager]:
    """The real manager, but for the process: *boot* says how a start of one ends."""

    class Manager(GatewayManager):
        def __init__(self, spec: GatewaySpec) -> None:
            super().__init__(spec)
            kind = "early_manager" if _LATER in spec.mcp_target_env else "brokers_manager"
            assert getattr(boot, kind) is None
            setattr(boot, kind, self)

        def spawn(self) -> None:
            env = {**self._spec.mcp_target_env, GATEWAY_PATH_ENV: gateway_path()}
            self._process = _Process(env)  # type: ignore[assignment]
            boot.processes.append(self._process)  # type: ignore[arg-type]

        async def _start_locked(self) -> bool:
            if self.is_running or self._adopted:
                return True
            how = boot.starts.pop(0) if boot.starts else "spawned"
            if how == "raised":
                raise OSError("no process can be started")
            if how == "spawned":
                self.spawn()
                await boot.astep("coming up")
            self._adopted = how == "adopted"
            return how != "failed"

        async def _terminate_process(self, *, grace_secs: float) -> None:
            process, self._process = self._process, None
            if process is not None:
                await boot.astep("ending")
                process.returncode = 0  # type: ignore[misc]

        async def _clear_stale_socket(self) -> None:
            return None

        async def _control_roundtrip(self, frame: dict[str, Any]) -> dict[str, Any] | None:
            if frame["type"] == "owner-port":
                boot.ports.append(frame["port"])
                return {"type": "owner-port-set", "port": frame["port"]}
            assert frame["type"] == "replace-targets"
            boot.lists.append(frame)
            if refusal := gatewayd._checked_target_swap(frame)[0]:  # gatewayd's own check
                return {"type": "replace-targets-rejected", "reason": refusal}
            if not self.is_running:
                return None
            process, answer = self._process, boot.answers(self)
            await boot.astep("taking the list")
            if answer is not None:
                process.servers = frame["targets"]  # type: ignore[union-attr]
            return answer

    return Manager


@pytest.fixture
def boot(tmp_path, toggle_home, monkeypatch):
    """A home whose agent file declares two servers to share; no gatewayd is real."""
    _without_the_shells_targets(monkeypatch)
    boot = _Boot(tmp_path, toggle_home)
    boot.configure()
    boot.declare(srv=[], two=["-V"])
    manager = _play(boot)
    monkeypatch.setattr(manager_mod, "GatewayManager", manager)
    monkeypatch.setattr(gw, "GatewayManager", manager)
    rewrite, save = gw.rewrite_agents, gw.save_pass

    def rewrite_agents(**inputs: Any) -> Any:
        return boot.step("rewriting", partial(rewrite, **inputs))

    def save_pass(approvals: Any) -> Any:
        return boot.step("saving the approvals", partial(save, approvals))

    monkeypatch.setattr(gw, "rewrite_agents", rewrite_agents)
    monkeypatch.setattr(gw, "save_pass", save_pass)
    yield boot
    boot.go.set()


@pytest.fixture
def early(boot, runtime_fabric_on, monkeypatch):
    """The same home with the switch on, and the module that starts the daemon early."""
    from kiro_crew.slack import mcp_broker_early_fabric

    spec = mcp_broker_early_fabric._spec_without_servers

    def spec_without_servers(cfg: Any) -> Any:
        return boot.step("reading the settings", partial(spec, cfg))

    monkeypatch.setattr(mcp_broker_early_fabric, "_spec_without_servers", spec_without_servers)
    return mcp_broker_early_fabric


# --- the daemon is the broker's -------------------------------------------------


@pytest.mark.asyncio
async def test_the_daemon_is_up_while_the_servers_are_worked_out_and_then_takes_them(boot, early):
    boot.held = "rewriting"
    async with boot.start() as orch:
        await boot.reaches("rewriting")
        await boot.early_is_up(orch)
        (process,) = boot.processes
        assert process.env[_LATER] == "1" and process.servers == {}
        await boot.done()
        # The one process serves both, under a manager that is the broker's in every field:
        # a respawn of it starts with the servers, and is not told to wait for them.
        assert boot.processes == [process]
        assert boot.serving() == {"SRV", "TWO -V"}
        began, built = boot.early_manager, boot.brokers_manager
        assert orch._mcp_gateway_manager is began and live_manager.live_manager() is began
        assert began._spec == built._spec and _LATER not in began._spec.mcp_target_env
        assert began.owner_port == built.owner_port == _PORT
        assert boot.ports == [_PORT]  # once, as by any start: each time is a row in the audit
        assert boot.left_to_the_watch is False and orch._mcp_gateway_early is None


@pytest.mark.asyncio
async def test_every_setting_of_the_broker_is_the_early_daemons_too(boot, early):
    """A setting the early start reads differently costs every boot a second process."""
    default = McpGatewayConfig()
    numbers = {
        field.name: getattr(default, field.name) + 100
        for field in dataclasses.fields(GatewaySpec)
        if type(getattr(default, field.name, None)) is int
    }
    assert len(numbers) >= 10
    kept = ["srv", "x" * 256]  # as long a name as a frame can carry
    boot.configure(**numbers, keep_alive_servers=kept, socket_path=str(boot.tmp / "s" / "gw"))
    async with boot.start() as orch:
        await boot.done()
        assert len(boot.processes) == 1 and boot.lists[0]["keep_alive"] == kept
        spec = orch._mcp_gateway_manager._spec
        assert {name: getattr(spec, name) for name in numbers} == numbers
        assert spec.keep_alive_servers == tuple(kept)


@pytest.mark.asyncio
async def test_what_the_brokers_start_derives_is_the_early_daemons_too(boot, early):
    """An owned server is offered in the environment of a process, which no frame changes,
    and the room for servers grows with their number."""
    boot.configure(event_subscriptions={"enabled": True}, max_backends=1)
    async with boot.start() as orch:
        await boot.done()
        offer = boot.processes[0].env[owned_targets.OFFER_ENV]
        assert offer and len(boot.processes) == 1
        spec = orch._mcp_gateway_manager._spec
        assert spec.mcp_target_env[owned_targets.OFFER_ENV] == offer and spec.max_backends > 1


@pytest.mark.asyncio
async def test_the_early_daemon_folds_the_path_part_the_rewrite_folds(boot, early, monkeypatch):
    """gatewayd hashes a launch with the part it was spawned with, and approves it by that."""
    pin = partial(boot.step, "the rewrite's turn", gw.pin_gateway_part)
    monkeypatch.setattr(gw, "pin_gateway_part", pin)
    boot.held = "the rewrite's turn"
    async with boot.start() as orch:
        await boot.reaches(boot.held)
        await boot.early_is_up(orch)
        monkeypatch.setenv("PATH", os.pathsep.join([str(boot.tmp), os.environ["PATH"]]))
        await boot.done()
        (process,) = boot.processes
        assert process.env[GATEWAY_PATH_ENV] == pinned_gateway_spec_path()


@pytest.mark.asyncio
async def test_what_changed_after_the_daemon_started_is_in_its_list(boot, early, monkeypatch):
    """An agent file edited meanwhile, and a server this boot is the first to share."""
    monkeypatch.setattr(
        overlay_prune, "reclaim_set_aside_overlays", lambda _overlays: boot.step("beginning")
    )
    boot.held = "beginning"
    async with boot.start() as orch:
        await boot.early_is_up(orch)
        assert "new" not in orch._cfg.mcp_gateway.stub_servers
        boot.declare(srv=["--edited"], new=["--new"])
        await boot.done()
        assert len(boot.processes) == 1 and len(boot.lists) == 1
        assert boot.serving() == {"SRV --edited", "NEW --new"}


@pytest.mark.asyncio
async def test_a_server_whose_name_has_a_slash_is_in_the_list(boot, early):
    """Declared for every agent, it is in each agent's file under a name without the slash."""
    settings = boot.agents.parent / "settings" / "mcp.json"
    settings.parent.mkdir(exist_ok=True)
    launch = {"command": _APPROVED_CMD, "args": ["--three"]}
    settings.write_text(json.dumps({"mcpServers": {"npm:@scope/three": launch}}))
    async with boot.start():
        await boot.done()
        assert len(boot.processes) == 1
        assert boot.serving() == {"SRV", "TWO -V", "SCOPE_THREE --three"}


# --- where it cannot be, the broker's own start follows ---------------------------


def _second_start(boot: _Boot, orch: Any) -> None:
    """The early process is gone, and the broker's own start went on without it."""
    *_ended, last = boot.processes
    assert boot.alive() == [last] and _LATER not in last.env
    assert _named(_targets(last.env)) == {"SRV", "TWO -V"}
    assert orch._mcp_gateway_manager is boot.brokers_manager
    assert orch._mcp_gateway_early is None and boot.left_to_the_watch is False


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["a setting", "the owned servers", "the gateway's port"])
async def test_what_a_running_daemon_cannot_change_gets_its_own_daemon(boot, early, what):
    orch = boot.orchestrator()
    boot.held = "rewriting"
    if what == "a setting":
        boot.configure(max_backends=99)
    elif what == "the owned servers":
        boot.configure(event_subscriptions={"enabled": True})
    async with boot.start(orch):
        await boot.reaches("rewriting")
        await boot.early_is_up(orch)
        if what == "the gateway's port":
            # Read by the start of the broker that follows the rewrite, and by its retry.
            orch.dashboard_state._listener_bound_port = _PORT + 1
        await boot.done()
        assert len(boot.processes) == 2 and boot.lists == []
        # The early one has ended before the next one starts on its socket.
        assert boot.steps[-2:] == ["ending", "coming up"]
        _second_start(boot, orch)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["failed", "adopted", "raised"])
async def test_a_start_that_got_no_process_of_its_own_is_no_early_daemon(boot, early, how):
    """An adopted one is another gateway's leftover: the broker's start, which has the
    servers, asks it what it serves."""
    boot.starts = [how]
    async with boot.start() as orch:
        await boot.done()
        assert boot.lists == []
        _second_start(boot, orch)


@pytest.mark.asyncio
async def test_settings_the_early_start_cannot_read_are_only_logged(
    boot, early, monkeypatch, caplog
):
    def spec_without_servers(_cfg: Any) -> None:
        raise OSError("the settings cannot be read")

    monkeypatch.setattr(early, "_spec_without_servers", spec_without_servers)
    async with boot.start() as orch:
        await boot.done()
        assert boot.serving() == {"SRV", "TWO -V"} and boot.left_to_the_watch is False
        assert orch._mcp_gateway_manager is boot.brokers_manager
        assert "could not start the daemon early" in caplog.text


@pytest.mark.asyncio
async def test_a_start_that_keeps_failing_is_retried_as_any(boot, early):
    boot.starts = ["failed", "failed"]
    async with boot.start() as orch:
        await boot.done()
        assert orch._mcp_gateway_manager is None and boot.processes == []
        assert orch._mcp_gateway_pending is boot.brokers_manager
        assert not orch._mcp_gateway_start_retry.done()
        assert boot.left_to_the_watch is False


@pytest.mark.asyncio
async def test_a_daemon_that_does_not_take_the_list_is_replaced(boot, early):
    boot.answers = lambda _manager: None
    async with boot.start() as orch:
        await boot.done()
        assert len(boot.processes) == 2 and len(boot.lists) == 1
        _second_start(boot, orch)


@pytest.mark.asyncio
async def test_approvals_that_cannot_be_saved_reach_no_daemon(boot, early, monkeypatch):
    def save_pass(_approvals: Any) -> None:
        raise OSError("the store cannot be written")

    monkeypatch.setattr(gw, "save_pass", save_pass)
    async with boot.start() as orch:
        await boot.done()
        assert boot.lists == []
        _second_start(boot, orch)
        assert orch._mcp_unsaved_approvals is not None  # the watch writes them


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("servers", "kept"),
    [
        pytest.param({"my-two": ["-V"], "my_two": ["-V"]}, [], id="two names for one entry"),
        pytest.param({"two": ["two\nlines"]}, [], id="a line break in a launch"),
        pytest.param({"wide\u3000space": []}, [], id="a name that does not print"),
        pytest.param({}, ["wide\u3000space"], id="such a name to keep alive"),
        pytest.param({}, ["x" * 257], id="a long name to keep alive"),
    ],
)
async def test_servers_no_frame_can_carry_get_the_daemon_they_always_had(
    boot, early, caplog, servers, kept
):
    """A spawn takes them, where gatewayd refuses a frame with a warning and a denied audit
    row. So none is sent, and the start that follows warns of nothing."""
    servers = {"srv": [], **servers}
    boot.configure(keep_alive_servers=kept)
    boot.declare(**servers)
    async with boot.start() as orch:
        await boot.done()
        assert boot.lists == [] and len(boot.processes) == 2
        named = {f"{la.target_stem(name)} {' '.join(args)}" for name, args in servers.items()}
        assert boot.serving() == {name.strip() for name in named}
        assert orch._mcp_gateway_manager is boot.brokers_manager
        assert orch._mcp_gateway_manager._spec.keep_alive_servers == tuple(kept)
        assert boot.left_to_the_watch is False
        said = [record for record in caplog.records if "starts again" in record.getMessage()]
        assert [record.levelname for record in said] in ([], ["INFO"])


@pytest.mark.asyncio
async def test_servers_with_no_launch_get_the_daemon_they_always_had(boot, early):
    boot.configure(stub_overrides={"srv": True, **dict.fromkeys(http_rule.CREW_NAMES, False)})
    missing = {"command": str(boot.tmp / "no-such-program"), "args": []}
    boot.declare(srv=missing)
    async with boot.start() as orch:
        await boot.done()
        assert boot.lists == [] and len(boot.processes) == 2
        (process,) = boot.alive()
        assert process.servers == {} and _LATER not in process.env
        assert orch._mcp_gateway_manager is boot.brokers_manager


# --- a kill, a failure and a stop in the window -------------------------------------


@pytest.mark.asyncio
async def test_a_daemon_killed_and_started_again_meanwhile_takes_the_list(boot, early):
    """Its watchdog starts the next one with the same mark, so that one waits too."""
    boot.held = "rewriting"
    async with boot.start() as orch:
        await boot.reaches("rewriting")
        await boot.early_is_up(orch)
        boot.processes[0].returncode = -9
        boot.early_manager.spawn()
        await boot.done()
        assert len(boot.processes) == 2 and boot.processes[1].env[_LATER] == "1"
        assert boot.serving() == {"SRV", "TWO -V"}
        assert orch._mcp_gateway_manager is boot.early_manager


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before the list", "with the list", "and not yet again"])
async def test_a_daemon_killed_just_before_or_with_the_list_is_replaced(boot, early, when):
    """One that came up since holds no list, and nothing would send it one again. A manager
    whose process is gone has a watchdog already, and a second start would add another."""

    def killed(manager: Any) -> dict[str, Any] | None:
        manager._process.returncode = -9
        if when == "with the list":
            manager.spawn()
        return {"type": "targets-replaced", "complete": True}

    boot.held = "rewriting"
    async with boot.start() as orch:
        await boot.reaches("rewriting")
        await boot.early_is_up(orch)
        if when == "before the list":
            boot.processes[0].returncode = -9
        else:
            boot.answers = killed
        await boot.done()
        _second_start(boot, orch)


@pytest.mark.asyncio
async def test_a_daemon_stopped_while_it_takes_the_list_is_not_the_brokers(boot, early):
    """A Share press gives it the list while the boot's own pass fails and stops it: a
    manager that stops starts nothing again."""
    boot.held = "taking the list"
    async with boot.start() as orch:
        await boot.reaches("taking the list")
        began = boot.early_manager
        async with began._lifecycle_lock:  # its stop waits here, with the process still up
            dropped = asyncio.ensure_future(early.drop(orch))
            await async_wait_until(lambda: began._stopping)
            boot.go.set()
            await async_wait_until(lambda: len(boot.processes) == 2)
        await finished(dropped, "the early daemon's stop")
        await boot.done()
        _second_start(boot, orch)


@pytest.mark.asyncio
async def test_a_rewrite_that_fails_leaves_no_daemon_and_no_chat_waiting(boot, early, monkeypatch):
    sock = str(boot.tmp / "s" / "gw")
    boot.configure(socket_path=sock)
    hold(sock)

    up = threading.Event()

    def rewrite_agents(**_inputs: Any) -> None:
        up.wait(FALLBACK_TIMEOUT_SECS)
        raise OSError("the overlay folder cannot be written")

    monkeypatch.setattr(gw, "rewrite_agents", rewrite_agents)
    live_manager.hold_starts_until_boot_apply()
    boot.held = "ending"
    try:
        async with boot.start() as orch:
            await boot.early_is_up(orch)
            up.set()
            await boot.reaches("ending")
            assert live_manager._BOOT_APPLY.is_set()  # no chat waits for the process to end
            await boot.done()
            assert boot.alive() == [] and len(boot.processes) == 1
            assert orch._mcp_gateway_early is None
            assert orch._mcp_gateway_manager is None and orch._mcp_gateway_pending is None
            assert not http_listener.next_daemon_due(sock)
            assert boot.left_to_the_watch is True  # its first poll starts the broker again
    finally:
        release()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step",
    [
        "reading the settings",
        "coming up",
        "rewriting",
        "saving the approvals",
        "taking the list",
        "ending",
    ],
)
async def test_a_stop_of_the_gateway_leaves_no_process(boot, early, step):
    """At every step of the start, and while that step hangs, a rewrite for one."""
    boot.held = step
    if step == "ending":
        boot.answers = lambda _manager: None  # so the early one is ended by the boot itself
    async with boot.start() as orch:
        await boot.reaches(step)
        if step != "reading the settings":
            await boot.reaches("coming up")  # so there is a process to leave behind
        stop = asyncio.ensure_future(orch._stop_mcp_broker_for_exit())
        await async_wait_until(lambda: orch._mcp_auto_share_task is None)  # it is cancelled
        if step in ("coming up", "ending"):
            boot.go.set()  # a process is seen through its start, and through its end
        await finished(stop, "the stop")
        assert boot.alive() == [] and orch._mcp_gateway_early is None
        assert boot.task.cancelled()
        assert orch._mcp_gateway_manager is None and orch._mcp_gateway_pending is None
        assert len(boot.processes) == (step != "reading the settings")


# --- the starts that have no early daemon -------------------------------------------


@pytest.mark.parametrize(
    "why", ["no server has a stub", "no support here", "staggered", "is up", "starts already"]
)
def test_no_daemon_is_started_early_where_the_broker_starts_none(boot, early, monkeypatch, why):
    """No loop runs here, so a start of one would raise."""
    from kiro_crew import mcp_gateway
    from kiro_crew.dashboard import cautious_boot

    orch = boot.orchestrator()
    assert orch._cfg.mcp_gateway.stub_servers
    if why == "no server has a stub":
        orch._cfg.mcp_gateway.stub_servers = []
    elif why == "no support here":
        monkeypatch.setattr(mcp_gateway, "is_gateway_supported", lambda: False)
    elif why == "staggered":
        monkeypatch.setattr(cautious_boot, "start_is_staggered", lambda: True)
    elif why == "is up":
        orch._mcp_gateway_manager = object()
    else:
        orch._mcp_gateway_pending = object()
    early.begin(orch)
    assert not hasattr(orch, "_mcp_gateway_early")


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["staggered", "a target in the environment", "one in agent.env"])
async def test_a_start_with_no_early_daemon_has_its_broker_after_the_rewrite(
    boot, early, monkeypatch, why
):
    """A gateway started from a shared server's shell inherits that daemon's targets, the
    spawn lays ``agent.env`` over what it inherits, and a daemon takes no target for a server
    it has one for."""
    from kiro_crew.dashboard import cautious_boot

    if why == "staggered":
        monkeypatch.setattr(cautious_boot, "start_is_staggered", lambda: True)
    elif why == "a target in the environment":
        monkeypatch.setenv("KIROCREW_MCP_TARGET_SRV", "another-launch")
    else:
        settings = json.loads((boot.tmp / "config.json").read_text())
        settings["agent"] = {"env": {"MC_MCP_TARGET_SRV": "another-launch"}}
        (boot.tmp / "config.json").write_text(json.dumps(settings))
    async with boot.start() as orch:
        await boot.done()
        assert boot.steps == ["rewriting", "coming up"]
        assert orch._mcp_gateway_manager is boot.brokers_manager
        assert _LATER not in boot.processes[0].env and boot.serving()


@pytest.mark.asyncio
async def test_off_the_boot_is_mains_and_loads_nothing_of_this(
    boot, runtime_fabric_off, monkeypatch
):
    from kiro_crew import slack

    monkeypatch.setitem(sys.modules, "kiro_crew.slack.mcp_broker_early_fabric", None)
    monkeypatch.delattr(slack, "mcp_broker_early_fabric", raising=False)
    async with boot.start() as orch:
        await boot.done()
        assert boot.steps == ["rewriting", "coming up"]
        (process,), manager = boot.processes, boot.brokers_manager
        assert _LATER not in process.env and boot.lists == []
        assert boot.serving() == {"SRV", "TWO -V"}
        assert orch._mcp_gateway_manager is manager and not hasattr(orch, "_mcp_gateway_early")


# --- with a real gatewayd ------------------------------------------------------------


@pytest.fixture
def real(tmp_path, toggle_home, short_sock_dir, runtime_fabric_on, monkeypatch):
    """A home whose gatewayd is a real process: Kiro Crew's own core server, and another."""
    _without_the_shells_targets(monkeypatch)
    boot = _Boot(tmp_path, toggle_home)
    boot.sock = short_sock_dir / "gw.sock"
    boot.overlay = tmp_path / "overlay"
    boot.configure(socket_path=str(boot.sock), overlay_dir=str(boot.overlay))
    core = agent.managed_mcp_spec_entry("kirocrew-core", include_opt_in=True)
    boot.declare(**{"srv": [_FAKE_SERVER, str(tmp_path / "srv")], "kirocrew-core": core})
    for name in ("_PING_TIMEOUT_SECS", "_SOCKET_READY_TIMEOUT_SECS"):
        monkeypatch.setattr(manager_mod, name, FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(http_session, "_DAEMON_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    rewrite, replace = gw.rewrite_agents, target_replace.replace_targets
    spawn = GatewayManager._spawn_once

    def rewrite_agents(**inputs: Any) -> Any:
        return boot.step("rewriting", partial(rewrite, **inputs))

    async def replace_targets(*change: Any, **more: Any) -> Any:
        await boot.astep("handing over")
        return await replace(*change, **more)

    async def spawn_once(manager: GatewayManager) -> None:
        await spawn(manager)
        boot.steps.append("spawned")

    monkeypatch.setattr(gw, "rewrite_agents", rewrite_agents)
    monkeypatch.setattr(target_replace, "replace_targets", replace_targets)
    monkeypatch.setattr(GatewayManager, "_spawn_once", spawn_once)
    yield boot
    boot.go.set()
    release()


def _stub(overlay: Path, server: str) -> dict[str, Any]:
    """What a rewrite wrote to *overlay* for a chat with the one agent and *server*."""
    written = json.loads((overlay / "a.json").read_text(encoding="utf-8"))["mcpServers"]
    return {"name": server, **written[server]}


def _stub_ahead(boot: _Boot, server: str) -> dict[str, Any]:
    """The same, before the boot's rewrite has written it."""
    cfg = KiroCrewConfig.load()
    inputs = rewrite_kwargs(cfg, frozenset(cfg.mcp_gateway.stub_servers))
    approvals = la.load_approvals()
    approvals.auto = True
    overlay = boot.tmp / "ahead"
    rewriter.rewrite_agents(**{**inputs, "overlay_dir": overlay}, approvals=approvals)
    return _stub(overlay, server)


@pytest.mark.asyncio
async def test_a_chat_that_asks_before_the_real_daemon_has_its_list_is_served(real):
    """It asks for Kiro Crew's own server, which starts with no sandbox: not every test
    machine can build one."""
    real.held = "handing over"
    async with real.start() as orch:
        await real.reaches("handing over")
        process = orch._mcp_gateway_early.manager._process
        argv = _stub(real.overlay, "kirocrew-core")["args"]
        argv = argv[argv.index(http_session.STUB_MODULE) + 1 :]
        reader, writer = await transport.connect(real.sock, limit=1 << 20)
        frame = http_front._register_for("kirocrew-core", argv, os.getpid(), "tok-core")
        writer.write(json.dumps(frame).encode() + b'\n{"type": "ensure_backend"}\n')
        await writer.drain()
        registered = json.loads(await finished(reader.readline(), "the registration"))
        assert registered["type"] == "registered"
        await real.done()
        assert json.loads(await finished(reader.readline(), "the answer"))["type"] == "ready"
        writer.close()
        assert orch._mcp_gateway_manager._process is process and process.returncode is None
    assert process.returncode is not None
    assert recorded(real.tmp / "srv") == []  # nobody asked for the other server


@pytest.mark.asyncio
async def test_a_chat_that_asks_right_after_the_spawn_gets_its_server_and_the_next_waits_for_nothing(
    real, caplog
):
    def asks(chat: str, entry: dict[str, Any]) -> Any:
        return http_session.serve_over_http(
            str(real.sock), os.getpid(), f"dashboard:{chat}", f"stub-{chat}", [entry]
        )

    caplog.set_level("INFO", logger=http_session.__name__)
    ahead = _stub_ahead(real, "kirocrew-core")
    real.held = "rewriting"
    async with real.start() as orch:
        await real.reaches("spawned")
        first = asyncio.ensure_future(asks("a", ahead))
        await real.early_is_up(orch)
        assert not first.done()
        await real.done()
        (server,) = await finished(first, "the first chat's start")
        assert server["type"] == "http"
        assert "waited" in caplog.text
        caplog.clear()
        (server,) = await finished(asks("b", _stub(real.overlay, "kirocrew-core")), "the next one")
        assert server["type"] == "http" and "waited" not in caplog.text
