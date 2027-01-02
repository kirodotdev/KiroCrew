"""``gateway_entry``: a plain gateway start takes ``cli.main``'s steps without its module.

Two ways reach one list of steps. ``kiro_crew.cli.main`` reads the command line with every
command's parser and calls ``gateway_entry.start``; the entry points read a plain one with
the gateway's own arguments and call the same function. These tests run both with each step
spied and compare the order and the environment each leaves, name the command lines that go
to the full parser, and pin that the short way loads no other command.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from own_thread_patch_helpers import patch_on_this_thread
from sel_helpers import _make_event

import kiro_crew.sel as sel_mod
from kiro_crew import _bootstrap, cli, cli_server, gateway_entry
from kiro_crew.cli_gateway_arguments import add_gateway_arguments
from kiro_crew.sandbox_precreate import _LIVE_TARGET_PRECREATE_CONTENT
from kiro_crew.sel import SecurityEventLog
from kiro_crew.service import live_target
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

SRC = str(Path(gateway_entry.__file__).resolve().parents[1])


# ── which command lines take the short way ──────────────────────────────────


@pytest.mark.parametrize(
    "argv",
    [
        ["gateway"],
        ["gateway", "--no-open", "--port", "5476"],
        ["gateway", "--test-mode", "--approval", "yolo"],
        ["gateway", "--headless"],
        ["gateway", "--seed", "demo", "--seed-replace"],
    ],
)
def test_a_gateway_command_line_that_parses_is_taken(argv: list[str]) -> None:
    assert callable(gateway_entry.slim_gateway(argv))


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["chat"],
        ["-v", "gateway"],
        ["gateway", "--help"],
        ["gateway", "-h"],
        ["gateway", "--no-such-option"],
        ["gateway", "extra"],
        ["gateway", "--port"],
        ["gateway", "--approval", "everything"],
    ],
)
def test_every_other_command_line_goes_to_the_full_parser(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert gateway_entry.slim_gateway(argv) is None
    assert capsys.readouterr() == ("", "")  # what to print is the full parser's to say


def test_both_ways_read_the_same_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    """One definition of the arguments, so every option means the same on both ways."""
    import argparse

    parser = argparse.ArgumentParser()
    add_gateway_arguments(parser)
    argv = ["gateway"]
    for action in parser._actions:
        option = action.option_strings[0] if action.option_strings else ""
        if option in ("", "-h"):
            continue
        argv.append(option)
        if action.nargs != 0:
            argv.append("reads" if action.choices else "7")
    seen: list[argparse.Namespace] = []
    for name in ("before_arguments", "after_arguments"):
        monkeypatch.setattr(cli, name, lambda *_a: None)
    monkeypatch.setattr(gateway_entry, "start", lambda args, **_how: seen.append(args))
    monkeypatch.setattr(sys, "argv", ["kirocrew", *argv])
    cli.main()
    run = gateway_entry.slim_gateway(argv)
    assert run is not None
    run()
    through_cli, short = (dict(vars(args)) for args in seen)
    assert through_cli.pop("no_jail") is False  # the top-level option no gateway step reads
    assert short == through_cli
    assert len(short) > 10


@pytest.mark.parametrize("entry", [["gateway"], ["gateway", "--help"], ["status"]])
def test_the_entry_points_pick_the_same_way(
    monkeypatch: pytest.MonkeyPatch, entry: list[str]
) -> None:
    """``_bootstrap._import_cli`` picks for the console script and ``python -m kiro_crew``."""
    monkeypatch.setattr(sys, "argv", ["kirocrew", *entry])
    picked = _bootstrap._import_cli()
    assert (picked is cli.main) == (entry != ["gateway"])


# ── the steps ───────────────────────────────────────────────────────────────


@pytest.fixture
def run_steps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[Callable[[], object]], tuple[list[str], dict[str, str | None]]]:
    """Run one way with every step replaced by a note: the steps and the environment."""
    import faulthandler

    from kiro_crew import (
        cli_server,
        crashpad_inherit,
        data_home_owner,
        gateway_early_start,
        numpy_blas_pool,
        platform_compat,
        reexec_children,
        sandbox_launch_mark,
    )
    from kiro_crew.crew_log import read_budget
    from kiro_crew.dashboard import state
    from kiro_crew.mcp_gateway import agent_socket

    def run(path: Callable[[], object]) -> tuple[list[str], dict[str, str | None]]:
        steps: list[str] = []

        def note(name: str, answer: Any = None) -> Callable[..., Any]:
            return lambda *_a, **_k: steps.append(name) or answer

        early = SimpleNamespace(mise="mise", build_info=SimpleNamespace(result=lambda: ("b", "c")))
        lock = SimpleNamespace(release=note("lock released"))
        with (
            monkeypatch.context() as m,
            patch_on_this_thread("asyncio.run", side_effect=note("asyncio.run")),
        ):
            for module, name, answer in (
                (platform_compat, "ensure_utf8_console", None),
                (sandbox_launch_mark, "note", None),
                (data_home_owner, "root_run_refusal", ""),
                (platform_compat, "limit_malloc_arenas", platform_compat.MallocArenaCap()),
                (numpy_blas_pool, "load_numpy_single_threaded", None),
                (platform_compat, "log_malloc_arena_cap", None),
                (agent_socket, "record_boot_agent_socket", None),
                (platform_compat, "ensure_line_buffered_stdout", None),
                (crashpad_inherit, "detach_inherited_crash_handler", None),
                (faulthandler, "enable", None),
                (read_budget, "mark_gateway_process", None),
                (reexec_children, "adopt_inherited_children", None),
                (gateway_early_start, "start_early", early),
                (state, "set_build_info", None),
                (cli_server, "_gateway", None),
            ):
                m.setattr(module, name, note(name, answer))
            for name, answer in (
                ("refuse_unusable_port", None),
                ("_detect_project_dir", str(tmp_path / "project")),
                ("size_path_resolver_for_gateway", None),
                ("_refuse_unpersistable_data_home", None),
                ("_drop_backend_identity", None),
                ("maybe_reexec", False),
                ("ensure_data_home", None),
                ("_setup_cli_logging", None),
                ("_isolate_test_mode_kiro_home", None),
                ("boot_platform", None),
                ("run_preflight_checks", None),
                ("disarm_inherited_alarm", False),
                ("_install_crash_guard", None),
                ("_install_child_watcher", None),
                ("GatewayLock", SimpleNamespace(acquire=note("lock taken", lock))),
                ("_start_gateway_log_after_lock", None),
                ("_sign_in_after_refusal", None),
            ):
                m.setattr(cli, name, note(name, answer))
            m.setenv("KIROCREW_HOME", str(tmp_path / "home"))
            # A checkout a gateway has started from holds a boot image, and with one a
            # plain start is a staged one: no image, as on a fresh checkout.
            m.setenv("KIROCREW_BOOT_IMAGE", "0")
            m.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
            m.setenv("KIROCREW_SANDBOX_LEVEL", "strict")
            m.delenv("KIROCREW_PROJECT_DIR", raising=False)
            m.setenv("KIROCREW_SEL_CLIENT_PID", "1")  # so that undo takes out what a run sets
            m.delenv("KIROCREW_SEL_CLIENT_PID")
            m.setattr(sys, "argv", ["kirocrew", "gateway", "--no-open"])
            before = dict(os.environ)
            path()
            after = dict(os.environ)
        changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
        return steps, {k: after.get(k) for k in changed}

    return run


def test_both_ways_run_the_same_steps_in_the_same_order(run_steps) -> None:
    def short() -> None:
        run = gateway_entry.slim_gateway(sys.argv[1:])
        assert run is not None
        run()

    steps, env = run_steps(cli.main)
    assert run_steps(short) == (steps, env)
    assert steps[:3] == ["ensure_utf8_console", "note", "refuse_unusable_port"]
    assert steps[-3:] == ["asyncio.run", "lock released", "_sign_in_after_refusal"]
    # Before anything writes a security record: a gateway is not the app backend it was
    # started from.
    assert steps.index("_drop_backend_identity") < steps.index("maybe_reexec")
    # Before a second thread or a child; the lock before anything of the previous run moves.
    assert steps.index("limit_malloc_arenas") < steps.index("start_early")
    assert steps.index("load_numpy_single_threaded") < steps.index("start_early")
    assert steps.index("boot_platform") < steps.index("GatewayLock")
    assert steps.index("lock taken") < steps.index("_start_gateway_log_after_lock")
    assert env["KIROCREW_SANDBOX_ACTIVE"] is None and env["KIROCREW_SANDBOX_LEVEL"] is None
    assert env["KIROCREW_PROJECT_DIR"]


def test_a_start_remembers_where_the_security_log_ends(
    run_steps, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The step after the start, and the gateway's own stop: a log cut after that is told."""
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    log = SecurityEventLog(base_dir=tmp_path / "log", sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    for i in range(4):
        now = datetime.now(tz=timezone.utc).isoformat()  # an old entry is not taken as the end
        log.log(_make_event(event_id=f"e{i}", timestamp=now))
    record = log._dir / "crew-log" / "audit-end" / "end.json"

    def serve(*_args: object, **_kwargs: object) -> None:
        assert not record.exists()  # no part of the start before the gateway serves does this
        with asyncio.Runner() as runner:
            runner.run(cli_server._watch_log_end())
        wait_until(record.exists)

    def start() -> None:
        with patch_on_this_thread("asyncio.run", side_effect=serve):
            cli.main()

    run_steps(start)
    assert "sel-end" not in {thread.name for thread in threading.enumerate()}
    lines = log._path.read_bytes().splitlines(keepends=True)
    log._path.write_bytes(b"".join(lines[:-2]))
    assert log.verify_integrity(detailed=True).status == "unverifiable"


@pytest.mark.parametrize("fits", [True, False])
def test_a_staged_start_takes_every_step_but_the_imports_before_its_loop(
    run_steps, monkeypatch: pytest.MonkeyPatch, fits: bool
) -> None:
    """The governance ceiling, the refusals and the lock come before the first answer. numpy,
    the two early children and the big imports are the loop's, behind the page
    (``test_staged_start``), unless the data home turns out to need the other order."""

    def short() -> None:
        run = gateway_entry.slim_gateway(sys.argv[1:])
        assert run is not None
        run()

    from kiro_crew import staged_start

    every, env = run_steps(short)
    monkeypatch.setattr(staged_start, "wanted", lambda *_a, **_k: True)
    monkeypatch.setattr(staged_start, "fits", lambda _cfg: fits)
    ran: list[Any] = []
    monkeypatch.setattr(staged_start, "run", lambda cfg, kwargs, *, began: ran.append(began))
    steps, staged_env = run_steps(short)
    assert staged_env == env and len(ran) == fits
    if fits:
        of_the_loop = ["load_numpy_single_threaded", "start_early", "set_build_info", "_gateway"]
        assert steps == [step for step in every if step not in of_the_loop]
    else:
        assert sorted(steps) == sorted(every)
        assert steps.index("boot_platform") < steps.index("load_numpy_single_threaded")
        assert steps.index("load_numpy_single_threaded") < steps.index("start_early")


def test_the_homes_env_file_counts_before_a_staged_listener_opens(
    run_steps, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With the log open, which gets what is said about the file, and with no vault opened
    in front of the page: a reference stays one."""
    from kiro_crew import staged_start
    from kiro_crew.config import loader

    (tmp_path / "home").mkdir()
    lines = ("KIROCREW_PORT=7777", "SLACK_BOT_TOKEN=secret://SLACK_BOT_TOKEN")
    (tmp_path / "home" / ".env").write_text("\n".join(lines), encoding="utf-8")
    for name in ("KIROCREW_PORT", "SLACK_BOT_TOKEN"):
        monkeypatch.setenv(name, "")  # so that undo takes out what the start sets
        monkeypatch.delenv(name)
    monkeypatch.setattr(loader, "resolve_env_credentials", pytest.fail)
    monkeypatch.setattr(staged_start, "wanted", lambda *_a, **_k: True)
    monkeypatch.setattr(staged_start, "fits", lambda _cfg: True)
    seen: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(
        staged_start,
        "run",
        lambda *_a, **_k: seen.append(
            (os.environ.get("KIROCREW_PORT"), os.environ.get("SLACK_BOT_TOKEN"))
        ),
    )
    run = gateway_entry.slim_gateway(["gateway"])
    assert run is not None
    steps, _env = run_steps(run)
    assert seen == [("7777", "secret://SLACK_BOT_TOKEN")]
    assert "_start_gateway_log_after_lock" in steps


# ── what only some starts load ──────────────────────────────────────────────


def test_every_other_start_imports_what_a_saved_chat_takes_before_the_rest() -> None:
    """The order the next start imports in is the one this start's modules finished in. A
    staged start reads its chats once it has the first part, so that part comes first."""
    import ast
    import inspect
    import textwrap

    from kiro_crew.gateway_imports import CHATS_MODULE

    tree = ast.parse(textwrap.dedent(inspect.getsource(gateway_entry.start)))
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    named = [
        node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
        for node in sorted(imports, key=lambda node: node.lineno)
    ]
    rest = ["kiro_crew.cli_server", "kiro_crew.dashboard.state"]
    assert named.index(CHATS_MODULE) < min(named.index(name) for name in rest)


def test_the_live_target_spellings_are_the_service_modules() -> None:
    assert gateway_entry._LIVE_TARGET_FILE == live_target.pointer_path().name
    assert gateway_entry._LIVE_TARGET_HANDED_OVER == live_target.EXEC_MARKER
    for document in (live_target.NO_TARGET_DOCUMENT, _LIVE_TARGET_PRECREATE_CONTENT):
        assert json.loads(document) == gateway_entry._NO_LIVE_TARGET


@pytest.mark.parametrize(
    ("pointer", "marker", "asked"),
    [
        pytest.param(None, None, False, id="no pointer"),
        pytest.param(_LIVE_TARGET_PRECREATE_CONTENT, None, False, id="what the sandbox leaves"),
        pytest.param(b'{"checkout": "/some/worktree"}', None, True, id="a target"),
        pytest.param(b'{"checkout": null, "previous": "/w"}', None, True, id="anything else"),
        pytest.param(b"not json", None, True, id="a damaged pointer"),
        pytest.param(None, "1", True, id="handed over"),
    ],
)
def test_only_a_start_with_a_live_target_asks_the_service_module(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pointer: bytes | None,
    marker: str | None,
    asked: bool,
) -> None:
    monkeypatch.setattr(cli, "config_dir", lambda: tmp_path)
    monkeypatch.delenv(live_target.EXEC_MARKER, raising=False)
    if marker is not None:
        monkeypatch.setenv(live_target.EXEC_MARKER, marker)
    if pointer is not None:
        (tmp_path / "live_target.json").write_bytes(pointer)
    calls: list[list[str]] = []
    monkeypatch.setattr(live_target, "maybe_reexec", lambda argv: calls.append(argv) or True)
    assert gateway_entry.maybe_reexec(["gateway"]) is asked
    assert calls == ([["gateway"]] if asked else [])


@pytest.mark.parametrize("pending", [0.0, 12.5])
def test_only_an_inherited_deadline_loads_the_stall_watchdog(
    monkeypatch: pytest.MonkeyPatch, pending: float
) -> None:
    from kiro_crew.dashboard import loop_watchdog

    monkeypatch.setattr(loop_watchdog, "disarm_inherited_alarm", lambda: True)
    monkeypatch.setattr(gateway_entry.signal, "ITIMER_REAL", 0, raising=False)
    monkeypatch.setattr(
        gateway_entry.signal, "getitimer", lambda _which: (pending, 0.0), raising=False
    )
    assert gateway_entry.disarm_inherited_alarm() is bool(pending)


def test_a_host_without_a_process_alarm_has_none_to_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(gateway_entry.signal, "getitimer", raising=False)
    assert gateway_entry.disarm_inherited_alarm() is False


#: What the short way must not load before the gateway's own big imports: the other
#: commands, and what only a start with a live target, an alarm or an old ``requests`` needs.
_NOT_BEFORE_THE_LOCK = (
    "kiro_crew.cli",
    "kiro_crew.cli_help",
    "kiro_crew.cli_parser_agent",
    "kiro_crew.cli_server",
    "kiro_crew.dashboard.loop_watchdog",
    "kiro_crew.dashboard.state",
    "kiro_crew.service",
    "aiohttp",
    "requests",
)


def test_the_short_way_loads_no_other_command(tmp_path: Path) -> None:
    """The real module in a fresh interpreter, up to the step that starts the big imports."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "live_target.json").write_bytes(_LIVE_TARGET_PRECREATE_CONTENT)
    (home / "update_next_start.json").write_bytes(b"")
    code = (
        "import json, sys\n"
        "from kiro_crew import _bootstrap, gateway_early_start\n"
        "def stop(_ask):\n"
        "    print('LOADED ' + json.dumps(sorted(sys.modules)))\n"
        "    raise SystemExit(0)\n"
        "gateway_early_start.start_early = stop\n"
        "sys.argv = ['kirocrew', 'gateway', '--no-open']\n"
        "_bootstrap._import_cli()()\n"
    )
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP")
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={
            **{k: v for k, v in os.environ.items() if k.upper() in keep},
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "KIROCREW_HOME": str(home),
            "KIROCREW_PROJECT_DIR": str(tmp_path),
            # Else a staged start opens the real listener on the default port.
            "KIROCREW_BOOT_IMAGE": "0",
            "PYTHONPATH": SRC,
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        cwd=str(tmp_path),
        capture_output=True,
        **UTF8_TEXT,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    [line] = [ln for ln in result.stdout.splitlines() if ln.startswith("LOADED ")]
    loaded = set(json.loads(line.removeprefix("LOADED ")))
    assert "kiro_crew.gateway_entry" in loaded
    assert sorted(loaded & set(_NOT_BEFORE_THE_LOCK)) == []
