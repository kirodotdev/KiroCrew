"""A gateway whose own files an update has removed can finish its start, stop, restart and update.

It can import nothing by then, so what those paths import where they use it has to be
loaded while the files are there (``kiro_crew.late_imports``).
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_helpers import _make_orchestrator

import kiro_crew
from kiro_crew import late_imports
from kiro_crew.dashboard import tab_restore
from kiro_crew.testing.wait import await_until, default_timeout, finished

#: One worker: the child below that imports the whole gateway starts once.
pytestmark = pytest.mark.xdist_group(name="late_imports_children")

_PACKAGE = Path(kiro_crew.__file__).parent

#: Everything these files do belongs to the start behind the ready line, a turn that is
#: running, a stop, a restart or the overnight update.
_WHOLE_FILES = (
    "apps/boot_start.py",
    "dashboard/chat_trust_restart.py",
    "dashboard/chat_turn/permission_prompt.py",
    "dashboard/chat_turn/queue_cycle.py",
    "dashboard/chat_turn/queue_drain.py",
    "dashboard/chat_turn/steer_queue.py",
    "dashboard/chat_turn/tool_approval.py",
    "dashboard/chat_turn/tool_results.py",
    "dashboard/chat_turn/tool_rows.py",
    "dashboard/chat_turn/turn_ending.py",
    "dashboard/chat_turn/turn_reply_seams.py",
    "dashboard/chat_turn/turn_stats.py",
    "dashboard/crash_dump_store.py",
    "dashboard/handlers/updates_apply.py",
    "dashboard/restart_resume.py",
    "dashboard/server_runtime/session_restore.py",
    "dashboard/server_runtime/start_around_tabs.py",
    "dashboard/slot_persistence/metadata_codec.py",
    "dashboard/tab_restore.py",
    "gateway_restart.py",
    "llm_helpers_parts/tool_approval.py",
    "llm_helpers_parts/turn_stream.py",
    "platform_compat_runtime.py",
    "pre_exec_stops.py",
    "quiescence.py",
    "restart_admission.py",
    "restart_session_close.py",
    "slack/restart_in_place.py",
    "slack/gateway_runtime/after_ready.py",
    "slack/gateway_runtime/exit_path.py",
    "slack/gateway_runtime/saved_chats_barrier.py",
    "slack/gateway_runtime/start_stop.py",
    "slack/gateway_runtime/update_schedule.py",
    "subagent_restart_resume.py",
    "update_boot_apply.py",
    "update_overnight.py",
    "update_restart_ready.py",
    "work_holders.py",
)
#: Everything these files do is the account memory sync round, a held job: its first
#: round reads the stores and sends records minutes after the start.
_SYNC_ROUND_FILES = (
    "memory_cloud_sync/cloud.py",
    "memory_cloud_sync/control.py",
    "memory_cloud_sync/engine.py",
    "memory_cloud_sync/instance.py",
    "memory_cloud_sync/kinds.py",
    "memory_cloud_sync/local.py",
    "memory_cloud_sync/records.py",
    "memory_cloud_sync/restore_episode.py",
    "memory_cloud_sync/service.py",
    "memory_cloud_sync/state.py",
)
#: Only these functions do, or run long after the start: a held job, a new agent process.
#: What ``run`` itself calls behind the ready line is added to them (:func:`_behind_ready`).
_FUNCTIONS = {
    "acp/kas_engine_loader.py": {"_could_sign_in"},
    "acp/kas_env_launch.py": {"crew_connection_slug"},
    "acp/kas_host_auth.py": {"answer_from_vault", "vault_sign_in_refused"},
    "agent_materialization/managed_mcp.py": {"policy_cache_only_env"},
    "agent_sdk/kas_bundle.py": {"ensure_engine_at_startup"},
    "apps/backend.py": {"_start_app_backend_body"},
    "apps/backend_runtime/ports.py": {"_attributed_spawn"},
    "apps/hooks_integration.py": {"on_gateway_shutdown", "_stop_sandboxed_children"},
    "apps/hosts_sdk.py": {"_hc", "_audit", "confirm_due", "expire_hosts", "remove_host"},
    "apps/session_consent.py": {"_reconcile_after_ready"},
    "autonudge.py": {"start"},
    "config/live.py": {"_run", "_cycle", "_load_with_doc"},
    "connected_computers/disable.py": {"shutdown"},
    "dashboard/chat_api/slot_approval.py": {"sync_session_policies"},
    "dashboard/crew_api_structured_output.py": {"_is_result_call", "approve_result_call"},
    "dashboard/crew_api_unattended.py": {"approve_listed_call", "listed_call"},
    "dashboard/cloud_app_hosts_sweep.py": {"next_wait", "run", "sweep_once"},
    "dashboard/full_chat_waits.py": {"_readers"},
    "dashboard/handlers/config_pending.py": {"_sync"},
    "dashboard/server_runtime/config_watch.py": {"_config_watch_shutdown"},
    "dashboard/server_runtime/maintenance.py": {
        "_kick_session_search_index",
        "_remove_in_thread",
        "_prebuild_memory_in_thread",
    },
    "dashboard/stale_wake.py": {"enabled"},
    "slack/events_slash.py": {"_handle_restart"},
    "slack/gateway_runtime/mcp_broker.py": {
        "_auto_share_mcp_servers",
        "_publish_paused_share_note",
        "_stop_mcp_broker",
        "_stop_mcp_broker_for_exit",
    },
    # The check of each record a sync round sends (``records.put_input``).
    "memory_cloud_sync/restore_stores.py": {
        "validate_restorable",
        "_decode",
        "_semantic",
        "_lesson_shape",
    },
    "slack/gateway_runtime/memory_lifecycle.py": {"_repair_member_memory", "_stop_memory_startup"},
    "slack/gateway_runtime/service_boot.py": {"_schedule_session_start_sizing"},
}
#: In a file that registers a stop for the restart, the functions that stop something.
_STOPS = re.compile(r"(^|_)(stop|shutdown|end|close|before_exec)(_|$)")
#: Asked for only by a gateway whose own start has loaded it: the Slack relay, the
#: resource subscriptions of a running MCP broker, and the decision cards' store, which
#: the start loads with their preview on, and the switch when it goes on later.
_LOADED_BY_ITS_START = {
    "kiro_crew.dashboard.decision_cards",
    "kiro_crew.mcp_gateway.resource_subscriptions",
    "kiro_crew.slack.relay_inbound",
}

_CHILD = """\
import json, sys
sys.argv = ["kirocrew", "gateway"]
import kiro_crew.cli, kiro_crew.cli_server, kiro_crew.dashboard.server, kiro_crew.slack.gateway
from kiro_crew import late_imports
print(json.dumps({"failed": late_imports.load(), "loaded": sorted(sys.modules)}))
"""


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> set[str]:
    """What a process holds that imported the gateway and then :func:`late_imports.load`."""
    home = tmp_path_factory.mktemp("home")
    env = {**os.environ, "KIROCREW_HOME": str(home / "crew"), "KIRO_HOME": str(home / "kiro")}
    result = subprocess.run(
        [sys.executable, "-c", _CHILD],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=home,
        timeout=default_timeout(),
    )
    assert result.returncode == 0, result.stderr[-3000:]
    answer = json.loads(result.stdout.splitlines()[-1])
    assert answer["failed"] == []
    return set(answer["loaded"])


def _imports(function: ast.AST, after: int = 0) -> Iterator[tuple[int, str]]:
    """``(line, module)`` of each absolute import inside *function*, below line *after*."""
    for node in ast.walk(function):
        if getattr(node, "lineno", 0) <= after:
            continue
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.lineno, node.module
            for alias in node.names:
                name = f"{node.module}.{alias.name}"
                if _is_module(name):
                    yield node.lineno, name


def _is_module(name: str) -> bool:
    if not name.startswith("kiro_crew."):
        return False
    path = _PACKAGE.joinpath(*name.split(".")[1:])
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def _functions(relative: str) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse((_PACKAGE / relative).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _registers_a_stop(path: Path) -> bool:
    return "register_pre_exec_stop(" in path.read_text(encoding="utf-8")


def _paths() -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function on the paths, with the file it is in."""
    for relative in (*_WHOLE_FILES, *_SYNC_ROUND_FILES):
        yield from ((relative, function) for function in _functions(relative))
    for relative, names in _FUNCTIONS.items():
        found = [f for f in _functions(relative) if f.name in names]
        assert {f.name for f in found} == names, f"{relative}: a function moved"
        yield from ((relative, function) for function in found)
    for path in sorted(_PACKAGE.rglob("*.py")):
        if _registers_a_stop(path) and path.name != "pre_exec_stops.py":
            relative = path.relative_to(_PACKAGE).as_posix()
            for function in _functions(relative):
                if _STOPS.search(function.name) and not function.name.startswith("_register"):
                    yield relative, function


_RUN = "slack/gateway_runtime/service_boot.py"
_READY_LINE = 'print(f"KIROCREW_READY:'


def _behind_ready() -> tuple[ast.AsyncFunctionDef, int, set[str]]:
    """``run``, the line it says ready in, and the methods of its own it names below that."""
    text = (_PACKAGE / _RUN).read_text(encoding="utf-8")
    ready = text[: text.index(_READY_LINE)].count("\n") + 1
    run = next(f for f in _functions(_RUN) if f.name == "run")
    named = {
        node.attr
        for node in ast.walk(run)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        and node.lineno > ready
    }
    return run, ready, named


def _missing(relative: str, imports: Iterator[tuple[int, str]], loaded: set[str]) -> set[str]:
    return {
        f"{relative}:{line} {name}"
        for name, line in {name: line for line, name in imports}.items()
        if name not in loaded and name not in _LOADED_BY_ITS_START
    }


def test_a_stop_and_a_restart_import_nothing_new(loaded) -> None:
    missing: set[str] = set()
    for relative, function in _paths():
        missing |= _missing(relative, _imports(function), loaded)
    assert not missing, "name these in kiro_crew/late_imports.py"
    # Its join imports it: the restart waits that way for the search index's process.
    assert "multiprocessing.connection" in loaded


def test_the_start_behind_the_ready_line_imports_nothing_new(loaded) -> None:
    """It waits for the other saved chats, seconds in a large home, and then for every MCP
    server's first answer. An import that fails in it ends the gateway."""
    run, ready, named = _behind_ready()
    missing = _missing(_RUN, _imports(run, after=ready), loaded)
    found = set()
    for path in sorted((_PACKAGE / "slack" / "gateway_runtime").glob("*.py")):
        relative = path.relative_to(_PACKAGE).as_posix()
        for function in _functions(relative):
            if function.name in named:
                found.add(function.name)
                missing |= _missing(relative, _imports(function), loaded)
    assert {"_start_behind_saved_chats", "_init_autonudge", "_init_heartbeat"} <= found
    assert not missing, "name these in kiro_crew/late_imports.py"


#: ``kirocrew update`` whose install removes the folder the command runs from.
_UPDATE = """\
import sys
from kiro_crew import cli, cli_server_update
class Gone:
    def find_spec(self, name, path=None, target=None):
        raise ModuleNotFoundError(name)
cli_server_update._update = lambda **_options: sys.meta_path.insert(0, Gone())
sys.argv = ["kirocrew", "update"]
cli.main()
"""


def test_an_update_that_removes_the_running_version_ends_well(tmp_path) -> None:
    """A start that applies an armed update takes this command's status for the verdict."""
    crew = tmp_path / "crew"
    crew.mkdir()
    record = crew / "update_next_start.json"
    record.write_text(json.dumps({"pending_apply_error": "the last one failed"}), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", _UPDATE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "KIROCREW_HOME": str(crew), "KIRO_HOME": str(tmp_path / "kiro")},
        cwd=tmp_path,
        timeout=default_timeout(),
    )
    assert result.returncode == 0, result.stderr[-3000:]
    assert json.loads(record.read_text(encoding="utf-8"))["pending_apply_error"] == ""


#: ``kirocrew restart`` of a gateway whose start then removes the folder the command runs from.
_RESTART = """\
import os, socket, sys
from kiro_crew import cli_restart_in_place, cli_server_restart, platform_compat, port_resolution
asked = []
class Gone:
    def find_spec(self, name, path=None, target=None):
        asked.append(name)
        raise ModuleNotFoundError(name)
listener = socket.create_server(("127.0.0.1", 0))
port = listener.getsockname()[1]
def in_place(port, *, headless):
    sys.meta_path.insert(0, Gone())
    print(platform_compat.process_owns_port_listener(os.getpid(), port))
    print(port_resolution._gateway_module_roots.cache_info().currsize)
    cli_server_restart._print_token_url(port)
    return True
cli_restart_in_place.restart_in_place = in_place
cli_server_restart._print_running_cron_runs = lambda: None
cli_server_restart._restart(port)
print(asked)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="there a gateway never restarts in place")
def test_a_restart_that_removes_the_running_version_is_seen_to_its_end(tmp_path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _RESTART],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "KIROCREW_HOME": str(tmp_path / "c"), "KIRO_HOME": str(tmp_path / "k")},
        cwd=tmp_path,
        timeout=default_timeout(),
    )
    assert result.returncode == 0, result.stderr[-3000:]
    said = result.stdout.splitlines()
    assert (said[0], said[1], said[-1]) == ("True", "1", "[]"), result.stdout


@pytest.mark.asyncio
async def test_the_gateway_loads_them_once_it_is_ready_and_not_behind_its_chats(
    monkeypatch, capsys
) -> None:
    """A home with 400 open chats takes seconds to bring them back."""
    orch = _make_orchestrator(no_dashboard=True)
    orch._json_ready, orch._dashboard_port = True, 0
    for step in ("_init_services", "_start_embeddings", "_init_cron", "_init_api_server"):
        setattr(orch, step, AsyncMock())
    for step in ("_init_subagents", "_init_task_runner", "_install_shutdown_signal_handlers"):
        setattr(orch, step, MagicMock())
    printed: list[str] = []
    loading = asyncio.Event()

    async def _load(_state: object, _stop: object) -> None:
        printed.append(capsys.readouterr().out)
        loading.set()

    async def _chats_come_back() -> bool:
        await await_until(loading, what="the early loading")
        return False  # stopped meanwhile: the start ends here

    monkeypatch.setattr(late_imports, "load_after_start", _load)
    orch._wait_for_saved_chats = _chats_come_back
    monkeypatch.setattr("kiro_crew.session.cleanup_orphaned_sessions", MagicMock())
    monkeypatch.setattr("kiro_crew.platform_compat.raise_nofile_soft_limit", MagicMock())
    await finished(orch.run(), "the start")
    assert ["KIROCREW_READY:" in text for text in printed] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ended", "wait_s", "loads"),
    [
        (tab_restore.DONE, 3600.0, True),
        (None, 0.01, True),
        (tab_restore.STOPPED, 3600.0, False),
        (tab_restore.FAILED, 3600.0, False),
    ],
    ids=["chats-back", "chats-take-long", "stopped", "restore-failed"],
)
async def test_the_loading_waits_for_the_chats_for_a_short_time(
    monkeypatch, ended, wait_s, loads
) -> None:
    """The page that opens at once goes first; a home with many chats holds nothing for long."""

    asked: list[str] = []

    async def _wait(_state: object, stop: asyncio.Event) -> object:
        asked.append("the chats")
        if ended is None:
            await stop.wait()
        return ended

    monkeypatch.setattr(tab_restore, "wait_until_over", _wait)
    monkeypatch.setattr(late_imports, "CHATS_WAIT_S", wait_s)
    monkeypatch.setattr(late_imports, "import_module", asked.append)
    load = asyncio.ensure_future(late_imports.load_after_start(None, asyncio.Event()))
    await await_until(load, what="the early loading")
    assert asked == ["the chats", *(late_imports.MODULES if loads else ())]


@pytest.mark.asyncio
async def test_one_module_that_does_not_load_costs_only_itself(monkeypatch, caplog) -> None:
    assert all(importlib.util.find_spec(name) for name in late_imports.MODULES)
    monkeypatch.setattr(late_imports, "MODULES", ("kiro_crew.no_such_module", "json"))
    asked: list[str] = []

    def importing(name: str) -> None:
        asked.append(name)
        if name != "json":
            raise ModuleNotFoundError(name)

    monkeypatch.setattr(late_imports, "import_module", importing)
    assert late_imports.load() == ["kiro_crew.no_such_module"]
    await late_imports.load_after_start(None, asyncio.Event())
    assert asked == [*late_imports.MODULES] * 2
    said = [r.getMessage() for r in caplog.records if r.name == late_imports.logger.name]
    assert sum("ahead of their first use: kiro_crew.no_such_module" in line for line in said) == 2
