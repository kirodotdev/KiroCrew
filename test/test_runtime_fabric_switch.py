"""The ``runtime_fabric`` feature preview: off is main, read once at gateway start.

With the preview off (the default) every limit and default the fabric touches reads
as main's; the value is frozen into the process environment at gateway start, so a
live config edit moves nothing and every child inherits it.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import pytest

from kiro_crew import edition_locks, limits_off
from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig

REPO = Path(__file__).resolve().parents[1]
#: Spelled out, so the test names the variable a parent passes, not an import.
FABRIC_ENV = "KIROCREW_RUNTIME_FABRIC"

#: The limits main has: with the fabric off each stays in force.
MAIN_HAS = frozenset(
    {
        limits_off.SESSION_CAP,
        limits_off.SUBAGENT_QUEUE,
        limits_off.MEMORY_GATE,
        limits_off.CREATE_RATE,
        limits_off.WORK_LEDGER,
        limits_off.LEDGER_ITEMS,
        limits_off.SESSIONS_PER_CREATOR,
        limits_off.LIVE_SLOTS,
        limits_off.HOST_MEMORY,
        limits_off.PROCESS_CAP,
        limits_off.TASK_STEPS,
        limits_off.BACKGROUND_TURNS,
        limits_off.START_GATES,
        limits_off.PARENT_PLACES,
    }
)
#: The limits the fabric adds: main has none, so with the fabric off each reads lifted.
FABRIC_ADDS = frozenset(
    {
        limits_off.AGENT_BUDGET,
        limits_off.CPU_LANE,
        limits_off.START_PLACES,
        limits_off.START_BURST,
        limits_off.START_PAUSE,
    }
)


def _cfg(**previews: bool) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = dict(previews)
    return cfg


@pytest.fixture
def fabric_env(monkeypatch):
    """Start each test with the variable absent; the undo removes what a freeze wrote."""
    monkeypatch.setenv(FABRIC_ENV, "0")
    monkeypatch.delenv(FABRIC_ENV)
    return monkeypatch


@pytest.fixture
def sharing_gateway(monkeypatch):
    """A KAS gateway whose placement would share: only the fabric decides."""
    monkeypatch.setattr(limits_off, "_default_backend", lambda: "kas")
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    monkeypatch.setattr(limits_off, "_stored", lambda key: False)


def test_the_two_sets_cover_every_name():
    assert MAIN_HAS | FABRIC_ADDS == limits_off.NAMES
    assert not MAIN_HAS & FABRIC_ADDS


@pytest.mark.parametrize("name", sorted(limits_off.NAMES))
@pytest.mark.parametrize(
    "env",
    [
        {},
        {"KIROCREW_NO_LIMITS": "1"},
        {"KIROCREW_MEMORY_GUARDS": "1", "KIROCREW_START_LIMITS": "1"},
        {"KIROCREW_NO_AGENT_BUDGET": "1", "KIROCREW_NO_HIBERNATE": "1"},
    ],
    ids=["no-env", "no-limits-env", "guards-env", "budget-hibernate-env"],
)
def test_fabric_off_reads_main_for_every_name(fabric_env, sharing_gateway, name, env):
    """Main's answer off: each limit main has (its own key at main) in force, each one
    the fabric adds lifted, main's number kept. The retired variables, which nothing
    reads now, change none of it."""
    for key, value in env.items():
        fabric_env.setenv(key, value)
    assert limits_off.lifted(name) is (name in FABRIC_ADDS)
    # B=41b3bb88f3c value: KiroCrewConfig().session.max_per_creator
    assert limits_off.unless_unshared("session.max_per_creator", 256, 50) == 50
    # B=41b3bb88f3c value: KiroCrewConfig().agent.subagent_auto_max
    assert limits_off.unless_unshared(None, 256, 32) == 32
    assert limits_off.shares_processes() is False


def test_fabric_on_keeps_the_candidates_reading(fabric_env, sharing_gateway):
    fabric_env.setenv(FABRIC_ENV, "1")
    assert limits_off.lifted(limits_off.SESSIONS_PER_CREATOR) is True
    assert limits_off.lifted(limits_off.AGENT_BUDGET) is False
    assert limits_off.unless_unshared("session.max_per_creator", 256, 50) == 256


def test_main_defaults_are_back():
    cfg = KiroCrewConfig()
    assert cfg.session.max_per_creator == 50
    assert cfg.agent.subagent_auto_max == 32
    assert cfg.agent.chat_runtime_sharing_max_sessions == 10


def test_lts_reads_off_whatever_a_parent_passed(fabric_env, sharing_gateway):
    from kiro_crew.acp.chat_runtime_sharing import chat_runtime_sharing_enabled

    fabric_env.setattr("kiro_crew.edition.EDITION", "lts")
    fabric_env.setenv(FABRIC_ENV, "1")
    assert edition_locks.runtime_fabric_on() is False
    assert edition_locks.freeze_runtime_fabric(_cfg(runtime_fabric=True)) is False
    assert chat_runtime_sharing_enabled(_cfg(runtime_fabric=True)) is False
    assert limits_off.lifted(limits_off.SESSIONS_PER_CREATOR) is False


def test_a_live_config_edit_does_not_move_the_frozen_value(fabric_env):
    from kiro_crew.config import live

    assert edition_locks.freeze_runtime_fabric(_cfg(runtime_fabric=True)) is True
    fabric_env.setattr(live, "snapshot", lambda: _cfg())
    assert edition_locks.preview_on(edition_locks.RUNTIME_FABRIC) is False
    assert edition_locks.runtime_fabric_on() is True

    assert edition_locks.freeze_runtime_fabric(_cfg()) is False
    fabric_env.setattr(live, "snapshot", lambda: _cfg(runtime_fabric=True))
    assert edition_locks.runtime_fabric_on() is False


def _boot_lines(caplog, cfg) -> list[logging.LogRecord]:
    """What one freeze logs about the retired preview, at the level a gateway runs
    ``kiro_crew`` with by default (``cli_logging._setup_cli_logging``: WARNING, the
    one gate in front of gateway.log)."""
    root = logging.getLogger("kiro_crew")
    level = root.level
    root.setLevel(logging.WARNING)
    caplog.clear()
    try:
        edition_locks.freeze_runtime_fabric(cfg)
    finally:
        root.setLevel(level)
    return [r for r in caplog.records if "chat_runtime_sharing is stored true" in r.getMessage()]


def test_sharing_follows_the_fabric_not_the_stored_preview(fabric_env, caplog):
    from kiro_crew.acp.chat_runtime_sharing import (
        chat_runtime_sharing_enabled,
        chat_runtime_sharing_preview_on,
    )

    stored = _cfg(chat_runtime_sharing=True)
    lines = _boot_lines(caplog, stored)
    assert [r.levelno for r in lines] == [logging.WARNING]
    assert edition_locks.runtime_fabric_on() is False
    # B=41b3bb88f3c value: chat_runtime_sharing.chat_runtime_sharing_enabled(stored) -> True;
    # off, a stored preview runs main's sharing and moves main's route.
    assert chat_runtime_sharing_enabled(stored) is True
    assert chat_runtime_sharing_preview_on(stored) is True

    assert _boot_lines(caplog, _cfg(runtime_fabric=True, chat_runtime_sharing=True)) == []
    assert _boot_lines(caplog, _cfg(chat_runtime_sharing=False)) == []
    assert _boot_lines(caplog, _cfg()) == []
    edition_locks.freeze_runtime_fabric(_cfg(runtime_fabric=True))
    assert chat_runtime_sharing_enabled(_cfg(chat_runtime_sharing=False)) is True


class _Stop(Exception):
    """Ends ``run_gateway`` at its executor step."""


def test_run_gateway_freezes_before_anything_reads_the_fabric(fabric_env):
    import asyncio

    from kiro_crew.slack import gateway

    # A config is always built before ``run_gateway`` (and building one may read the
    # fabric, for a default), so recording starts at the call.
    cfg = _cfg()
    order: list[str] = []
    real_read = edition_locks.runtime_fabric_on

    def freeze(cfg):
        order.append("freeze")
        return False

    def read(*args):
        order.append("read")
        return real_read(*args)

    def executor():
        order.append("executor")
        raise _Stop

    fabric_env.setattr(edition_locks, "freeze_runtime_fabric", freeze)
    fabric_env.setattr(edition_locks, "runtime_fabric_on", read)
    # ``run_gateway`` runs on the ``slack.gateway`` facade's globals.
    fabric_env.setattr(gateway, "configure_default_executor", executor)
    with pytest.raises(_Stop):
        asyncio.run(gateway.run_gateway(cfg))
    assert order == ["freeze", "executor"]


@pytest.mark.parametrize(("fabric", "want"), [("0", 4), ("1", None)])
def test_a_workflow_run_with_no_concurrency_keeps_mains_width_with_the_fabric_off(
    fabric_env, fabric, want
):
    """Off there is no agent budget, so the service keeps main's fixed 4 instead of an
    unbounded fan-out (``workflows.service`` reads ``UNLIMITED`` with no budget)."""
    import asyncio
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import server
    from kiro_crew.workflows.service import WorkflowService

    seen: dict = {}

    async def create(**kwargs):
        seen.update(kwargs)
        raise _Stop

    fabric_env.setenv(FABRIC_ENV, fabric)
    fabric_env.setattr(WorkflowService, "create", create)
    fabric_env.setattr(server.KiroCrewConfig, "load", staticmethod(KiroCrewConfig))
    asyncio.run(server._initialize_workflow_service(MagicMock()))
    assert seen["concurrency"] == want


def test_a_stored_main_default_is_not_adopted_with_the_fabric_off(fabric_env, tmp_path, caplog):
    cfgp = tmp_path / "config.json"
    fabric_env.setattr(L, "config_path", lambda: cfgp)
    fabric_env.setattr(L, "config_dir", lambda: tmp_path)
    fabric_env.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    data = {
        "session": {"max_per_creator": 50},
        "agent": {"subagent_auto_max": 32, "chat_runtime_sharing_max_sessions": 10},
    }
    cfgp.write_text(json.dumps(data), encoding="utf-8")
    L._invalidate_config_cache()
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
    assert not [r for r in caplog.records if "adopted current default" in r.getMessage()]
    assert cfg.session.max_per_creator == 50
    assert cfg.agent.subagent_auto_max == 32
    on_disk = json.loads(cfgp.read_text(encoding="utf-8"))
    assert on_disk["session"]["max_per_creator"] == 50
    assert on_disk["agent"]["subagent_auto_max"] == 32
    assert on_disk["agent"]["chat_runtime_sharing_max_sessions"] == 10
    L._invalidate_config_cache()


def _child(code: str, env: dict[str, str]) -> str:
    """Run *code* in a child interpreter from the checkout, killed with its tree at the
    repo's default wait (half the per-test timeout)."""
    from kiro_crew.platform_compat import run_killing_tree_on_timeout
    from kiro_crew.testing.wait import default_timeout

    out = run_killing_tree_on_timeout(
        [sys.executable, "-c", code],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        start_new_session=True,
        timeout=default_timeout(),
        check=True,
    )
    return out.stdout.strip()


def test_a_child_gets_the_frozen_value_in_its_start_environment(fabric_env, tmp_path):
    """The daemon's spawn environment (``_scrub_sensitive_env`` over ``os.environ``, as
    ``GatewayManager._spawn_once`` builds it) carries the frozen value, and a process
    whose start environment carries it reads it without its config: here the live
    snapshot and the data home both say off. In-process: what a real child adds is the
    OS copying the environment across ``exec``."""
    from kiro_crew.config import live
    from kiro_crew.mcp_gateway.manager import _scrub_sensitive_env

    edition_locks.freeze_runtime_fabric(_cfg(runtime_fabric=True))
    env = _scrub_sensitive_env(dict(os.environ))
    assert env[FABRIC_ENV] == "1"
    (tmp_path / "config.json").write_text(
        json.dumps({"dashboard": {"feature_previews": {"runtime_fabric": False}}}),
        encoding="utf-8",
    )
    fabric_env.setenv("KIROCREW_HOME", str(tmp_path))
    fabric_env.setattr(live, "snapshot", lambda: _cfg(runtime_fabric=False))
    fabric_env.setenv(FABRIC_ENV, env[FABRIC_ENV])
    assert edition_locks.runtime_fabric_on() is True


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_importing_with_the_fabric_off_starts_no_thread_or_process(fabric_env):
    """The module's one real child: only a fresh interpreter shows what an import
    starts."""
    if not Path(f"/proc/{os.getpid()}/task").is_dir():
        pytest.skip("reads /proc")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    code = (
        "import os, threading\n"
        "import kiro_crew, kiro_crew.limits_off, kiro_crew.edition_locks\n"
        "import kiro_crew.agent_budget, kiro_crew.cpu_lane, kiro_crew.start_pause\n"
        "import kiro_crew.acp.chat_runtime_sharing, kiro_crew.config.loader\n"
        "kids = []\n"
        "for tid in os.listdir(f'/proc/{os.getpid()}/task'):\n"
        "    with open(f'/proc/{os.getpid()}/task/{tid}/children') as fh:\n"
        "        kids += fh.read().split()\n"
        "print(kiro_crew.edition_locks.runtime_fabric_on(), threading.active_count(), kids)\n"
    )
    assert _child(code, env) == "False 1 []"


def test_a_config_load_site_reads_the_raw_document_only_before_a_freeze(fabric_env):
    on = {"dashboard": {"feature_previews": {"runtime_fabric": True}}}
    assert edition_locks.runtime_fabric_on(on) is True
    assert edition_locks.runtime_fabric_on({"dashboard": []}) is False
    edition_locks.freeze_runtime_fabric(_cfg())
    assert edition_locks.runtime_fabric_on(on) is False


def test_the_floor_starts_every_test_with_the_fabric_off():
    """``conftest_limits_on._runtime_fabric_off``: an inherited ``=1`` (a shell under a
    gateway started on) is removed before the test runs: the rootdir floor's import-time
    pop (pinned on structure by ``test_the_rootdir_floor_pops_the_fabric_before_kiro_crew``)
    and the per-test floor."""
    assert FABRIC_ENV not in os.environ
    assert edition_locks.runtime_fabric_on() is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_fixture_turns_it_on_for_its_own_test():
    assert edition_locks.runtime_fabric_on() is True


def test_a_raw_freeze_on(tmp_path):
    """Writes ``os.environ`` raw, as a gateway start does, with no monkeypatch of its
    own: only the floor stands between this and the next test."""
    edition_locks.freeze_runtime_fabric(_cfg(runtime_fabric=True))
    assert os.environ[FABRIC_ENV] == "1"


@pytest.fixture(scope="class")
def _read_at_class_setup():
    return os.environ.get(FABRIC_ENV), edition_locks.runtime_fabric_on()


class TestAfterARawFreeze:
    """Set up after :func:`test_a_raw_freeze_on` when the two run in file order."""

    def test_a_class_fixture_and_the_body_read_off(self, _read_at_class_setup):
        assert _read_at_class_setup == (None, False)
        assert FABRIC_ENV not in os.environ
        assert edition_locks.runtime_fabric_on() is False


def _module_level_pop_and_first_kiro_import(source: str) -> tuple[int | None, int | None]:
    """Top-level statement index of ``os.environ.pop(<name>, ...)`` for the fabric's
    variable, and of the first top-level import of ``kiro_crew``; ``None`` for absent."""
    import ast

    pop_at = kiro_at = None
    for index, node in enumerate(ast.parse(source).body):
        if kiro_at is None and isinstance(node, (ast.Import, ast.ImportFrom)):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
            )
            if any(name == "kiro_crew" or name.startswith("kiro_crew.") for name in names):
                kiro_at = index
        call = node.value if isinstance(node, ast.Expr) else None
        if (
            pop_at is None
            and isinstance(call, ast.Call)
            and ast.unparse(call.func) == "os.environ.pop"
            and call.args
            and isinstance(call.args[0], ast.Constant)
            and call.args[0].value == edition_locks.RUNTIME_FABRIC_ENV
        ):
            pop_at = index
    return pop_at, kiro_at


def _floor_parts(source: str) -> tuple[str, ...]:
    import ast

    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "_FLOOR_PARTS" for t in node.targets)
            and isinstance(node.value, ast.Tuple)
        ):
            return tuple(e.value for e in node.value.elts if isinstance(e, ast.Constant))
    return ()


def test_the_rootdir_floor_pops_the_fabric_before_kiro_crew():
    """What a pytest started with the variable exported as ``1`` relies on, on the syntax
    tree: ``test/conftest_floor_home.py`` pops it at module level (not under a function or
    an ``if``), before any module-level ``kiro_crew`` import, and the rootdir
    ``conftest.py`` loads that part at its own import (``_FLOOR_PARTS``), for every test
    tree and every xdist worker."""
    home = (REPO / "test" / "conftest_floor_home.py").read_text(encoding="utf-8")
    pop_at, kiro_at = _module_level_pop_and_first_kiro_import(home)
    assert pop_at is not None, "no module-level os.environ.pop of the fabric's variable"
    assert kiro_at is None or pop_at < kiro_at
    assert "conftest_floor_home" in _floor_parts((REPO / "conftest.py").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('import os\nos.environ.pop("KIROCREW_RUNTIME_FABRIC", None)\n', True),
        ("import os\n", False),
        ('import os\ndef f():\n    os.environ.pop("KIROCREW_RUNTIME_FABRIC", None)\n', False),
        ('import os\nif X:\n    os.environ.pop("KIROCREW_RUNTIME_FABRIC", None)\n', False),
        ('import os\nos.environ.pop("OTHER", None)\n', False),
    ],
    ids=["module-level", "removed", "under-a-function", "under-an-if", "another-name"],
)
def test_the_structure_pin_tells_a_module_level_pop_from_the_rest(source, found):
    assert (_module_level_pop_and_first_kiro_import(source)[0] is not None) is found


def test_the_structure_pin_wants_the_pop_before_kiro_crew():
    late = 'import os\nimport kiro_crew\nos.environ.pop("KIROCREW_RUNTIME_FABRIC", None)\n'
    pop_at, kiro_at = _module_level_pop_and_first_kiro_import(late)
    assert kiro_at is not None and pop_at is not None and pop_at > kiro_at
    assert _floor_parts('_FLOOR_PARTS = ("a", "conftest_floor_home")\n') == (
        "a",
        "conftest_floor_home",
    )
    assert "conftest_floor_home" not in _floor_parts('_FLOOR_PARTS = ("a",)\n')
