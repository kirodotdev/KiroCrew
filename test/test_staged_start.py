"""Which gateway starts answer the page before the rest is loaded, and how such a start ends."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import (
    boot_image,
    cli,
    edition,
    gateway_entry,
    kept_grants,
    shutdown_event,
    staged_start,
    update_next_start,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader_credentials import env_path
from kiro_crew.platform import context as platform_context
from kiro_crew.shared_crew import preview
from kiro_crew.testing.wait import await_until, finished

# ── which starts ────────────────────────────────────────────────────────────


def _args(*options: str) -> argparse.Namespace:
    from kiro_crew.cli_gateway_arguments import gateway_parser

    return gateway_parser().parse_args(list(options))


@pytest.fixture
def plain(monkeypatch):
    """A process whose start is a plain one: whatever a test then changes decides."""
    monkeypatch.delenv("KIROCREW_BIND", raising=False)
    monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
    monkeypatch.setattr(boot_image, "knows_the_order", lambda: True)
    monkeypatch.setattr(edition, "is_lts", lambda: False)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(update_next_start, "read", update_next_start.NextStartState)
    context = SimpleNamespace(profile=platform_context.PROFILE_STANDALONE)
    monkeypatch.setattr(staged_start, "installed_context", lambda: context)
    return context


@pytest.mark.parametrize(
    "options", [(), ("--no-open",), ("--port", "7777"), ("--port", "auto"), ("--json-ready",)]
)
def test_a_plain_start_is_staged(plain, options) -> None:
    assert staged_start.wanted(_args(*options), live_target=False)
    assert staged_start.fits(KiroCrewConfig())


@pytest.mark.parametrize(
    "options", [("--headless",), ("--slack-only",), ("--seed", "demo"), ("--seed", "")]
)
def test_a_start_that_serves_no_page_or_a_fixture_is_not(plain, options) -> None:
    assert not staged_start.wanted(_args(*options), live_target=False)


def test_a_live_targets_start_is_not(plain) -> None:
    assert not staged_start.wanted(_args(), live_target=True)


def test_the_lts_edition_is_not(plain, monkeypatch) -> None:
    monkeypatch.setattr(edition, "is_lts", lambda: True)
    assert not staged_start.wanted(_args(), live_target=False)


def test_a_start_with_no_order_to_import_by_is_not(plain, monkeypatch) -> None:
    monkeypatch.setattr(boot_image, "knows_the_order", lambda: False)
    assert not staged_start.wanted(_args(), live_target=False)


@pytest.mark.parametrize("where", ["environment", "home"])
@pytest.mark.parametrize(
    ("name", "value", "staged"),
    [
        ("KIROCREW_BIND", "0.0.0.0", False),
        ("KIROCREW_BIND", "127.0.0.1", False),
        ("KIROCREW_BIND", "", True),
        (preview.PREVIEW_ENV, "1", False),
        (preview.PREVIEW_ENV, "0", True),
        ("KIROCREW_PORT", "7777", True),
    ],
)
def test_a_variable_that_names_another_listener_is_not(
    plain, monkeypatch, name, value, staged, where
) -> None:
    """Every other start reads the home's ``.env`` before its listener opens."""
    if where == "home":
        env_path().write_text(f"# mine\n{name}={value}\n", encoding="utf-8")
    else:
        monkeypatch.setenv(name, value)
    assert staged_start.fits(KiroCrewConfig()) is staged


def test_the_environment_wins_over_the_homes_file(plain, monkeypatch) -> None:
    env_path().write_text("KIROCREW_BIND=0.0.0.0\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_BIND", "")
    assert staged_start.fits(KiroCrewConfig())


def test_an_entry_port_is_not(plain) -> None:
    cfg = KiroCrewConfig()
    cfg.dashboard.entry_port = 7000
    assert not staged_start.fits(cfg)


def test_the_shared_crew_preview_is_not(plain, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)
    assert not staged_start.fits(KiroCrewConfig())


def test_a_managed_proxys_host_is_not(plain, monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.urls.devspaces_proxy_url", lambda _port: "https://proxy.example"
    )
    assert not staged_start.fits(KiroCrewConfig())


def test_an_armed_update_is_not(plain, monkeypatch) -> None:
    armed = update_next_start.NextStartState(armed_version="9.9.9", armed_at=1.0)
    monkeypatch.setattr(update_next_start, "read", lambda: armed)
    assert not staged_start.fits(KiroCrewConfig())


def test_an_edition_and_a_failed_composition_are_not(plain, monkeypatch) -> None:
    plain.profile = "a-companion"
    assert not staged_start.fits(KiroCrewConfig())
    monkeypatch.setattr(staged_start, "installed_context", lambda: None)
    assert not staged_start.fits(KiroCrewConfig())


def test_a_start_through_the_full_command_line_is_not(plain, monkeypatch) -> None:
    """A distribution that wraps ``cli.main`` gets every module loaded before the listener."""
    seen: list[dict[str, Any]] = []
    for name in ("before_arguments", "after_arguments"):
        monkeypatch.setattr(cli, name, lambda *_a: None)
    monkeypatch.setattr(gateway_entry, "start", lambda _args, **how: seen.append(how))
    monkeypatch.setattr(sys, "argv", ["kirocrew", "gateway"])
    cli.main()
    run = gateway_entry.slim_gateway(["gateway"])
    assert run is not None
    run()
    assert [sorted(how) for how in seen] == [[], ["began"]]


# ── how it runs and ends ────────────────────────────────────────────────────


class _Stage:
    """A stage that opened nothing, and says what was asked of it."""

    made: list["_Stage"] = []

    def __init__(self, _cfg: Any, *, port: int | None, no_open: bool, began: float) -> None:
        self.port, self.no_open, self.began = port, no_open, began
        self.gateway_stops_itself = False
        self.code = 0
        self.steps: list[str] = []
        _Stage.made.append(self)

    async def close(self) -> None:
        self.steps.append("closed")

    def exit_code(self) -> int:
        return self.code


@pytest.fixture
def no_stop():
    shutdown_event.clear()
    yield
    shutdown_event.clear()


@pytest.fixture
def stage(no_stop, monkeypatch):
    from kiro_crew.dashboard import first_stage

    _Stage.made = []
    monkeypatch.setattr(first_stage, "FirstStage", _Stage)
    return _Stage.made


@pytest.fixture
def left(monkeypatch) -> list[int]:
    """The statuses the process was ended with, in place of its end."""
    statuses: list[int] = []

    async def _leave(status: int) -> None:
        statuses.append(status)

    monkeypatch.setattr(staged_start, "_leave", _leave)
    return statuses


def _user_stop() -> str | None:
    """Who left the mark of a stop the person chose; ``None`` with no mark."""
    path = kept_grants.kept_dir() / kept_grants.USER_STOP_FILE
    return json.loads(path.read_text(encoding="utf-8"))["via"] if path.exists() else None


def _kwargs(port: str | None = None) -> dict[str, Any]:
    return {"port_override": port, "no_open": False}


async def _run(port: str | None = None) -> None:
    await staged_start.run(KiroCrewConfig(), _kwargs(port), began=12.5)


@pytest.mark.asyncio
@pytest.mark.parametrize(("asked", "port"), [(None, None), ("auto", 0), ("7777", 7777)])
async def test_the_stage_gets_the_port_that_was_asked_for(
    stage, left, monkeypatch, asked, port
) -> None:
    async def _start(_stage: Any, _kw: Any) -> None:
        return None

    monkeypatch.setattr(staged_start, "_start", _start)
    await _run(asked)
    assert (stage[0].port, stage[0].began, stage[0].steps) == (port, 12.5, ["closed"])


@pytest.mark.asyncio
async def test_the_rest_is_loaded_behind_the_page_and_then_the_gateway_runs(
    no_stop, monkeypatch
) -> None:
    """numpy before the first child, and the apps' frame origins once their registry is in."""
    from kiro_crew import cli_server, gateway_early_start, gateway_imports, numpy_blas_pool
    from kiro_crew.dashboard import state

    steps: list[str] = []
    built: Future[tuple[str, str]] = Future()
    built.set_result(("a-branch", "a1b2c3"))

    def note(step: str, answer: Any = None) -> Any:
        return lambda *_a, **_k: steps.append(step) or answer

    async def _begin() -> None:
        steps.append("page")

    async def _imports(
        give_way: Any, stopped: Any, *, until: str = "the end", left: float = 0.5
    ) -> float:
        assert (give_way, stopped()) == (stage.give_way, shutdown_event.is_set())
        steps.append(f"imports to {until}, {left} to give way")
        return left - 0.25

    async def _chats() -> None:
        steps.append("chats")

    async def _frames() -> None:
        steps.append("frame origins")

    async def _gateway(**kwargs: Any) -> None:
        assert kwargs == {"port_override": None, "mise_env": "mise", "listener": stage}
        steps.append("gateway")

    stage = SimpleNamespace(
        begin=_begin, open_chats=_chats, read_frame_origins=_frames, give_way=object()
    )
    monkeypatch.setattr(numpy_blas_pool, "load_numpy_single_threaded", note("numpy"))
    early = gateway_early_start.EarlyStart("mise", built)  # type: ignore[arg-type]
    monkeypatch.setattr(gateway_early_start, "start_early", note("children", early))
    monkeypatch.setattr(gateway_imports, "import_the_rest", _imports)
    monkeypatch.setattr(state, "set_build_info", note("build info"))
    monkeypatch.setattr(cli_server, "_gateway", _gateway)
    await staged_start._start(stage, {"port_override": None})  # type: ignore[arg-type]
    assert steps == [
        "page",
        "numpy",
        "children",
        f"imports to {gateway_imports.CHATS_MODULE}, 0.5 to give way",
        "chats",
        "imports to the end, 0.25 to give way",
        "frame origins",
        "build info",
        "gateway",
    ]

    # A stop during the imports ends the start there.
    steps.clear()
    shutdown_event.set()
    await staged_start._start(stage, {"port_override": None})  # type: ignore[arg-type]
    assert steps[:3] == ["page", "numpy", "children"] and len(steps) == 4


@pytest.mark.asyncio
async def test_a_stop_before_the_gateway_handles_one_ends_the_start(
    stage, left, monkeypatch
) -> None:
    async def _start(which: Any, _kw: Any) -> None:
        shutdown_event.set()
        try:
            await asyncio.Event().wait()
        finally:
            which.steps.append("start ended")

    monkeypatch.setattr(staged_start, "_start", _start)
    await finished(_run(), "a start that was stopped")
    assert stage[0].steps == ["start ended", "closed"] and left == [0]
    assert _user_stop() is None, "a service manager's stop is not the person's"


@pytest.mark.asyncio
async def test_ctrl_c_is_such_a_stop_and_a_start_that_cancels_itself_is_none(
    stage, left, monkeypatch, capsys
) -> None:
    """It is also the person's own, which ends the approval modes they had given."""
    begun = asyncio.Event()

    async def _start(_stage: Any, _kw: Any) -> None:
        begun.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(staged_start, "_start", _start)
    running = asyncio.create_task(_run())
    await await_until(asyncio.ensure_future(begun.wait()))
    assert _user_stop() is None
    running.cancel()  # what ``asyncio.Runner`` does with a SIGINT
    await await_until(running)
    assert left == [0] and capsys.readouterr().err == ""
    assert _user_stop() == "ctrl_c"
    kept_grants.withdraw_user_stop()

    async def _cancels_itself(_stage: Any, _kw: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(staged_start, "_start", _cancels_itself)
    await finished(_run(), "a start that failed")
    assert left == [0, 1] and "CancelledError" in capsys.readouterr().err
    assert _user_stop() is None


@pytest.mark.asyncio
async def test_a_stop_the_gateway_handles_is_left_to_it(stage, left, monkeypatch) -> None:

    async def _start(which: Any, _kw: Any) -> None:
        which.gateway_stops_itself = True
        shutdown_event.set()
        for _turn in range(20):  # a start that is cut ends in one of these
            await asyncio.sleep(0)
        which.steps.append("gateway stopped")

    monkeypatch.setattr(staged_start, "_start", _start)
    await finished(_run(), "a gateway that stops itself")
    assert stage[0].steps == ["gateway stopped", "closed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "status", "said"),
    [
        (SystemExit(3), 3, ""),
        (SystemExit(None), 0, ""),
        (SystemExit("no room"), 1, "no room"),
        (RuntimeError("a file is missing"), 1, "RuntimeError: a file is missing"),
    ],
)
async def test_a_start_that_fails_closes_what_it_opened_says_why_and_ends(
    stage, left, monkeypatch, capsys, error, status, said
) -> None:
    async def _start(_stage: Any, _kw: Any) -> None:
        raise error

    monkeypatch.setattr(staged_start, "_start", _start)
    await _run()
    assert left == [status] and stage[0].steps == ["closed"]
    told = capsys.readouterr().err
    assert said in told if said else told == ""


@pytest.mark.asyncio
async def test_a_gateway_that_fails_as_it_starts_ends_as_every_gateway_does(
    stage, left, monkeypatch
) -> None:
    async def _start(which: Any, _kw: Any) -> None:
        which.gateway_stops_itself = True
        raise RuntimeError("the vet could not run")

    monkeypatch.setattr(staged_start, "_start", _start)
    with pytest.raises(RuntimeError, match="the vet could not run"):
        await _run()
    assert left == [] and stage[0].steps == ["closed"]


@pytest.mark.asyncio
async def test_a_start_that_lost_its_listener_exits_as_a_gateway_that_did(
    stage, left, monkeypatch
) -> None:
    async def _start(which: Any, _kw: Any) -> None:
        which.code = 69

    monkeypatch.setattr(staged_start, "_start", _start)
    await _run()
    assert left == [69] and stage[0].steps == ["closed"]


@pytest.mark.asyncio
async def test_the_way_out_writes_what_is_queued_and_waits_for_no_thread(monkeypatch) -> None:
    from kiro_crew import cli_logging, platform_compat, pre_exec_stops, sel

    steps: list[Any] = []

    def _noted(owner: Any, name: str) -> None:
        async def drain(**_how: Any) -> None:
            steps.append(name)

        monkeypatch.setattr(owner, name, drain)

    _noted(pre_exec_stops, "drain_queued_writes")
    _noted(sel, "flush_audit_queue_before_hard_exit")
    _noted(cli_logging, "drain_log_queue_before_hard_exit")
    monkeypatch.setattr(platform_compat, "hard_exit", steps.append)
    monkeypatch.setitem(sys.modules, "kiro_crew.crew_log.emit", SimpleNamespace())
    await staged_start._leave(3)
    tail = ["flush_audit_queue_before_hard_exit", "drain_log_queue_before_hard_exit", 3]
    assert steps == ["drain_queued_writes", *tail]
    # A start that has loaded no chat has queued nothing for one, and loads nothing to end.
    steps.clear()
    monkeypatch.delitem(sys.modules, "kiro_crew.crew_log.emit")
    await staged_start._leave(0)
    assert steps == [*tail[:-1], 0]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has neither signal to handle")
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
async def test_a_sigterm_and_a_closed_terminal_ask_for_the_same_stop(
    stage, monkeypatch, name
) -> None:
    monkeypatch.setattr(signal, "getsignal", lambda _sig: signal.SIG_DFL)  # not under nohup
    staged_start._stop_on_signals()
    try:
        signal.raise_signal(getattr(signal, name))
        await await_until(asyncio.ensure_future(shutdown_event.wait()))
    finally:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            asyncio.get_running_loop().remove_signal_handler(sig)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no hangup")
async def test_a_start_under_nohup_outlives_its_terminal(stage, monkeypatch) -> None:
    monkeypatch.setattr(signal, "getsignal", lambda _sig: signal.SIG_IGN)
    staged_start._stop_on_signals()
    loop = asyncio.get_running_loop()
    assert loop.remove_signal_handler(signal.SIGTERM)
    assert not loop.remove_signal_handler(signal.SIGHUP)
