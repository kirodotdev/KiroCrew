"""Main's own tests for ``test_dashboard_server_composition_contract_owners.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import threading
import types
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web

import kiro_crew.dashboard.server as server


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


# ── the clauses the bootstrap carries ─────────────────────────────────────────


class _Watchdog:
    """A loop stall watchdog double recording what the heartbeat asks of it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def claim_lag_enrichment(self, lag: float) -> bool:
        self.calls.append(("claim", threading.current_thread().name))
        return sum(1 for name, _ in self.calls if name == "claim") == 1

    def default_executor_live(self, loop: asyncio.AbstractEventLoop) -> bool:
        return True

    def beat(self) -> None:
        self.calls.append(("beat", threading.current_thread().name))

    def take_reasons_pending(self) -> bool:
        # The first beat follows a held silence: its reasons are pending once.
        self.reasons_taken = getattr(self, "reasons_taken", 0) + 1
        return self.reasons_taken == 1

    def log_lag_enrichment(self, lag: float) -> None:
        self.calls.append(("log", threading.current_thread().name))


# ── the owners' own behaviour ─────────────────────────────────────────────────


@web.middleware
async def _through(request: web.Request, handler: Any) -> web.StreamResponse:
    return await handler(request)


def _skill_settings() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        auto_create_from_sessions=True,
        auto_refine_on_deviation=False,
        auto_min_tool_calls=3,
        auto_similarity_threshold=0.8,
        approval_required=True,
        max_auto_skills=7,
        stale_after_days=30,
        archive_after_days=90,
        generate_scripts=False,
        judge_model="auto",
    )


def _skill_hooks(monkeypatch: pytest.MonkeyPatch, state: Any) -> tuple[Any, Any]:
    staged: list[Any] = []
    consumed: list[Any] = []
    monkeypatch.setattr(server, "set_pending_staged_hook", staged.append)
    monkeypatch.setattr(server, "set_pending_consumed_hook", consumed.append)
    server._register_pending_skill_hooks(state)
    return staged[0], consumed[0]


class _Recorder:
    """A diagnostic recorder double: the source it is given, its start, and the stop
    the boot registers with the pre-exec seam."""

    instances: list[_Recorder] = []
    refuse_start = False

    def __init__(self) -> None:
        self.sources: dict[str, Any] = {}
        self.loops: list[Any] = []
        _Recorder.instances.append(self)

    def register_source(self, name: str, source: Any) -> None:
        self.sources[name] = source

    def start(self, loop: Any) -> None:
        if _Recorder.refuse_start:
            raise RuntimeError("no disk")
        self.loops.append(loop)

    async def stop_before_exec(self) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("is_macos", [False, True], ids=["linux", "macos"])
async def test_the_watchdog_budget_falls_back_to_the_managed_service_grace(
    monkeypatch: pytest.MonkeyPatch, is_macos: bool
) -> None:
    """A config failure must not erase the grace a managed service launch asked for:
    the watchdog is armed with the environment's budget and a fresh dump file, and
    on macOS also with the page-in reader and its shorter paging grace cap."""
    monkeypatch.setattr(server.platform_compat, "IS_MACOS", is_macos)
    steps: list[str] = []
    monkeypatch.setattr(server, "sweep_stale_dumps", lambda: steps.append("sweep"))
    monkeypatch.setattr(server, "rotate_dumps", lambda: steps.append("rotate"))
    monkeypatch.setattr(server, "open_dump_file", lambda: "dump.txt")

    def _unreadable(_environ: Any) -> float:
        raise OSError("config unreadable")

    monkeypatch.setattr(server, "load_loop_stall_exit_after", _unreadable)
    monkeypatch.setattr(server, "resolve_loop_stall_exit_after", lambda *, environ: 40)
    watchdog = MagicMock()
    monkeypatch.setattr(server, "LoopStallWatchdog", watchdog)
    monkeypatch.setattr(server, "hosted_by_desktop", lambda: False)
    assert await server._open_loop_watchdog({"KIROCREW_MANAGED": "1"}) is watchdog.return_value
    assert steps == ["sweep", "rotate"]
    expected: dict[str, Any] = {
        "dump_file": "dump.txt",
        "exit_after": 40.0,
        "desktop_hosted": False,
        "host_stalled": server.host_memory_stalled,
    }
    if is_macos:
        expected["loop_major_faults"] = server.read_loop_pageins_under_pressure
        expected["paging_grace_max"] = server.PAGING_GRACE_MAX_SECS_MACOS
    watchdog.assert_called_once()
    kwargs = dict(watchdog.call_args.kwargs)
    # The guard hold's step and the reason writer (test_loop_stall_guard_hold.py).
    assert isinstance(kwargs.pop("tree_hold"), server.TreeHold)
    assert callable(kwargs.pop("reasons"))
    assert kwargs == expected


def _dashboard_chain(**overrides: Any) -> web.Application:
    app = web.Application()
    kwargs: dict[str, Any] = {
        "deny_audit_middleware": _through,
        "host_canonical_redirect": _through,
        "host_validation_middleware": _through,
        "csrf_middleware": _through,
        "internal_secret": "per-boot",
        "port": 25300,
        "local_only": True,
        "tailnet_trust": None,
        "tailnet_host": "",
        "configured_host": "127.0.0.1",
        "dashboard_url": "",
    }
    server._install_dashboard_middlewares(app, **(kwargs | overrides))
    return app


def _layer(app: web.Application, name: str) -> Any:
    return next(mw for mw in app.middlewares if mw.__name__ == name)


def _sel_double(monkeypatch: pytest.MonkeyPatch, *targets: str) -> MagicMock:
    log = MagicMock()
    for target in targets:
        monkeypatch.setattr(target, lambda: log)
    return log
