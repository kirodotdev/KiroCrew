"""The steps of ``cli_server._gateway`` around ``run_gateway``: what comes first, what waits.

The mise answer is set before the process starts any other child, and the path resolver
pool is built right after it, ahead of the ``slack.gateway`` import. The Node check runs
beside that import and ends before the gateway starts anything. The launchd launcher repair
is handed to ``run_gateway`` as an after-ready step, so no part of the start waits for it.
What a cancelled Node check stops is in ``test_node_probe_tree_stop.py``.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from concurrent.futures import Future
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from kiro_crew import cli_server
from kiro_crew.atomic_write import on_event_loop
from kiro_crew.service import macos as svc_macos
from kiro_crew.testing.wait import await_until, default_timeout, finished
from kiro_crew.usage_limit_dev_fakes import ENV_FAKE_USAGE_FILE


class _Config:
    @classmethod
    def load(cls) -> "_Config":
        return cls()


@pytest.fixture
def order(monkeypatch, tmp_path: Path) -> list[str]:
    """The labels ``_gateway``'s steps leave, with everything outside the process doubled."""
    seen: list[str] = []

    async def _run_gateway(_cfg: object, *, node_check, after_ready, **_kw: object) -> None:
        await node_check
        seen.append("run_gateway")
        for step in after_ready:  # the gateway runs them once its dashboard answers
            await step()

    config_file = tmp_path / "config.json"
    config_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli_server, "run_gateway", _run_gateway)
    monkeypatch.setattr(cli_server, "config_path", lambda: config_file)
    monkeypatch.setattr(cli_server, "KiroCrewConfig", _Config)
    monkeypatch.setattr(cli_server, "activate_mise", lambda: seen.append("mise") or [])
    monkeypatch.setattr(
        "kiro_crew.executors.path_resolve_executor", lambda: seen.append("resolver pool")
    )
    monkeypatch.setattr("kiro_crew.cli._node_ok", lambda **_: seen.append("node check"))
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda **_: seen.append("node install"))
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)
    monkeypatch.setattr(svc_macos, "ensure_live_program", lambda **_: seen.append("launcher"))
    # Off: ``_gateway`` installs the developer usage fake when set, and nothing undoes it.
    monkeypatch.delenv(ENV_FAKE_USAGE_FILE, raising=False)
    return seen


def test_the_start_steps_come_in_order_and_the_launcher_repair_after_ready(
    order: list[str],
) -> None:
    asyncio.run(cli_server._gateway(no_dashboard=True))
    assert order == [
        "mise",
        "resolver pool",
        "node check",
        "node install",
        "run_gateway",
        "launcher",
    ]


def test_the_node_check_runs_beside_the_gateway_import_and_ends_before_the_gateway(
    monkeypatch,
) -> None:
    """The check ends only once ``slack.gateway`` is being imported, so a start that waits
    for it ahead of the import waits that out; the gateway starts only once it has ended."""
    importing = threading.Event()
    seen: list[str] = []

    async def _start(cfg: object, **kwargs: object) -> None:
        seen.append(f"gateway {cfg} {kwargs}")

    class _Gateway(ModuleType):
        def __getattr__(self, name: str) -> Any:
            if name != "run_gateway":
                raise AttributeError(name)
            importing.set()
            return _start

    def _node_ok(**_kwargs: object) -> bool:
        seen.append("node ok" if importing.wait(default_timeout()) else "import never began")
        return True

    monkeypatch.setitem(sys.modules, "kiro_crew.slack.gateway", _Gateway("kiro_crew.slack.gateway"))
    monkeypatch.setattr("kiro_crew.cli._node_ok", _node_ok)

    async def start() -> None:
        node_check = asyncio.create_task(cli_server._ensure_supported_node())
        await finished(
            cli_server.run_gateway("cfg", node_check=node_check, no_open=True), "the gateway start"
        )

    asyncio.run(start())
    assert seen == ["node ok", "gateway cfg {'no_open': True}"]


def test_a_start_cancelled_during_the_install_ends_only_once_the_install_has_stopped(
    monkeypatch,
) -> None:
    """Its Ctrl-C reaches the install through ``stop``; no gateway starts. The stand-in
    takes several turns of the loop to stop: a start that did not wait for it has ended
    by then."""
    from kiro_crew.slack import gateway

    seen: list[str] = []

    async def _gateway_started(*_args: object, **_kwargs: object) -> None:
        seen.append("gateway")

    async def _loop_turn() -> None:
        return None

    async def start() -> bool:
        loop = asyncio.get_running_loop()
        installing = asyncio.Event()

        def _install(*, stop: threading.Event) -> bool:
            loop.call_soon_threadsafe(installing.set)
            assert stop.wait(default_timeout()), "the install was never told to stop"
            for _ in range(5):
                asyncio.run_coroutine_threadsafe(_loop_turn(), loop).result(default_timeout())
            seen.append("start ended first" if starting.done() else "install stopped")
            return False

        monkeypatch.setattr("kiro_crew.cli._node_ok", lambda **_: False)
        monkeypatch.setattr("kiro_crew.cli._ensure_node", _install)
        monkeypatch.setattr(gateway, "run_gateway", _gateway_started)
        node_check = asyncio.create_task(cli_server._ensure_supported_node())
        starting = asyncio.create_task(cli_server.run_gateway("cfg", node_check=node_check))
        await await_until(installing, what="the install")
        starting.cancel()
        await finished(asyncio.wait({starting}), "the cancelled start")
        return starting.cancelled()

    assert asyncio.run(start())
    assert seen == ["install stopped"]


def test_an_early_mise_answer_is_set_before_the_first_child_starts(
    order: list[str], monkeypatch, caplog
) -> None:
    """The start waits for the answer without holding the loop, sets it, and only then
    starts the resolver children."""
    for name in ("PATH", "KC_TEST_TOOL_HOME"):
        monkeypatch.setenv(name, "before")  # put back whatever the start sets
    at_pool: list[str | None] = []
    monkeypatch.setattr(
        "kiro_crew.executors.path_resolve_executor",
        lambda: at_pool.append(os.environ.get("KC_TEST_TOOL_HOME")),
    )
    answer: Future[dict[str, str]] = Future()

    async def start() -> None:
        gateway = asyncio.create_task(cli_server._gateway(no_dashboard=True, mise_env=answer))
        done, _pending = await asyncio.wait({gateway}, timeout=0)
        assert not done and at_pool == []
        answer.set_result({"KC_TEST_TOOL_HOME": "/mise/tool", "PATH": "/mise/bin"})
        await finished(gateway, "the gateway start")

    with caplog.at_level("INFO", logger="kiro_crew.cli_server"):
        asyncio.run(start())
    assert at_pool == ["/mise/tool"]
    assert os.environ["PATH"] == "/mise/bin"
    assert "updated KC_TEST_TOOL_HOME, PATH" in caplog.text
    assert "run_gateway" in order and "mise" not in order  # not asked a second time


def test_a_usable_node_is_not_installed_again(order: list[str], monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.cli._node_ok", lambda **_: True)
    asyncio.run(cli_server._ensure_supported_node())
    assert order == []


def test_the_node_check_runs_off_the_event_loop(monkeypatch) -> None:
    """A timed-out probe waits for its tree to stop, a wait that must not freeze the loop."""
    on_loop: list[bool] = []
    monkeypatch.setattr("kiro_crew.cli._node_ok", lambda **_: on_loop.append(on_event_loop()))
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda **_: on_loop.append(on_event_loop()))
    asyncio.run(cli_server._ensure_supported_node())
    assert on_loop == [False, False]


def test_a_failed_launchd_launcher_repair_is_only_logged(
    order: list[str], monkeypatch, caplog
) -> None:
    def _refuse(**_kwargs: object) -> None:
        raise OSError("read-only Application Support")

    monkeypatch.setattr(svc_macos, "ensure_live_program", _refuse)
    with caplog.at_level("WARNING", logger="kiro_crew.cli_server"):
        asyncio.run(cli_server._repair_launchd_launcher())
    assert "live-gateway launcher" in caplog.text


def test_the_desktop_bundle_restores_no_missing_launcher_but_adopts_the_app(
    monkeypatch,
) -> None:
    calls: list[tuple[object, bool]] = []
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)
    monkeypatch.setattr(cli_server, "_launchd_launcher_restore_allowed", lambda: False)
    monkeypatch.setattr(
        svc_macos, "ensure_live_program", lambda **kw: calls.append((kw, on_event_loop()))
    )
    monkeypatch.setattr(
        svc_macos, "adopt_app_launch", lambda: calls.append(("adopt", on_event_loop())) or False
    )
    asyncio.run(cli_server._repair_launchd_launcher())
    assert calls == [({"restore_missing": False}, False), ("adopt", False)]


@pytest.mark.parametrize("restore_allowed", [True, False])
@pytest.mark.parametrize("adopted", [True, False])
def test_a_launcher_moved_onto_the_app_restarts_nothing(
    monkeypatch, adopted, restore_allowed
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)
    monkeypatch.setattr(cli_server, "_launchd_launcher_restore_allowed", lambda: restore_allowed)
    monkeypatch.setattr(svc_macos, "ensure_live_program", lambda **kw: calls.append("ensure"))
    monkeypatch.setattr(svc_macos, "adopt_app_launch", lambda: calls.append("adopt") or adopted)
    monkeypatch.setattr(svc_macos, "restart", lambda **kw: calls.append("restart") or True)
    asyncio.run(cli_server._repair_launchd_launcher())
    assert calls == ["ensure", "adopt"]


def test_the_app_adoption_holds_the_make_live_lock(monkeypatch) -> None:
    from kiro_crew.gateway_cutover import cutover
    from kiro_crew.loop_lock import LoopBoundLock

    monkeypatch.setattr(cutover, "_MAKE_LIVE_LOCK", LoopBoundLock())
    seen: list[bool] = []

    def _adopt() -> bool:
        seen.append(cutover._MAKE_LIVE_LOCK.locked())
        return False

    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)
    monkeypatch.setattr(svc_macos, "ensure_live_program", lambda **kw: None)
    monkeypatch.setattr(svc_macos, "adopt_app_launch", _adopt)
    asyncio.run(cli_server._repair_launchd_launcher())
    assert seen == [True]


def test_a_cancelled_repair_waits_for_the_adoption_and_frees_the_lock(monkeypatch) -> None:
    from kiro_crew.gateway_cutover import cutover
    from kiro_crew.loop_lock import LoopBoundLock

    monkeypatch.setattr(cutover, "_MAKE_LIVE_LOCK", LoopBoundLock())
    release = threading.Event()
    seen: list[bool] = []

    async def scenario() -> tuple[bool, bool]:
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()

        def _adopt() -> bool:
            loop.call_soon_threadsafe(entered.set)
            release.wait(default_timeout())
            seen.append(cutover._MAKE_LIVE_LOCK.locked())
            return False

        monkeypatch.setattr(svc_macos, "adopt_app_launch", _adopt)
        step = asyncio.create_task(cli_server._repair_launchd_launcher())
        await await_until(entered, what="the adoption")
        step.cancel()
        loop.call_soon(release.set)
        with pytest.raises(asyncio.CancelledError):
            await step
        return step.cancelled(), cutover._MAKE_LIVE_LOCK.locked()

    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)
    monkeypatch.setattr(svc_macos, "ensure_live_program", lambda **kw: None)
    assert asyncio.run(scenario()) == (True, False)
    assert seen == [True]


def test_a_failed_app_adoption_is_only_logged(monkeypatch, caplog) -> None:
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)
    monkeypatch.setattr(svc_macos, "ensure_live_program", lambda **kw: None)

    def boom() -> bool:
        raise OSError("read-only Application Support")

    monkeypatch.setattr(svc_macos, "adopt_app_launch", boom)
    with caplog.at_level("WARNING", logger="kiro_crew.cli_server"):
        asyncio.run(cli_server._repair_launchd_launcher())
    assert any(
        "rewrite the launchd live-gateway launcher" in r.getMessage() for r in caplog.records
    )


def test_a_failed_launcher_restore_still_adopts_the_app(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: True)

    def refuse(**_kwargs: object) -> None:
        raise OSError("read-only Application Support")

    monkeypatch.setattr(svc_macos, "ensure_live_program", refuse)
    monkeypatch.setattr(svc_macos, "adopt_app_launch", lambda: calls.append("adopt") or False)
    asyncio.run(cli_server._repair_launchd_launcher())
    assert calls == ["adopt"]


def test_no_launcher_is_repaired_where_the_gateway_may_not(monkeypatch) -> None:
    def _unreachable(**_kwargs: object) -> None:  # pragma: no cover -- proves the skip
        raise AssertionError("only a production instance on macOS repairs it")

    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: False)
    monkeypatch.setattr(svc_macos, "ensure_live_program", _unreachable)
    asyncio.run(cli_server._repair_launchd_launcher())
