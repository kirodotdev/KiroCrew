"""What the gateway's first answers load, in a fresh interpreter.

The page, the liveness probe, the local sign-in and the short session list need a small
part of the dashboard. Each group below is imported on top of the ones before it, in the
order a start needs them, and none may bring in the handlers package, the agent engine,
the Slack bot or the app manager: those are most of the application.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from test_mcp_slim_entry import _child_env

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: One child answers every test here, so they stay on one worker.
pytestmark = pytest.mark.xdist_group(name="first_request_imports")

_MARK = "MODULES "

#: The modules behind each answer, and what that answer must not load.
_STEPS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("the config", ("kiro_crew.config.loader",), ("kiro_crew.external_text", "aiohttp")),
    (
        "liveness",
        ("kiro_crew.dashboard.liveness",),
        ("kiro_crew.dashboard.loop_watchdog",),
    ),
    (
        "the request checks",
        ("kiro_crew.dashboard.token_auth", "kiro_crew.dashboard.crew_api_auth"),
        ("kiro_crew.members", "kiro_crew.hooks"),
    ),
    (
        "the local sign-in",
        (
            "kiro_crew.dashboard.local_secret_routes",
            "kiro_crew.dashboard.owner_identity",
            "kiro_crew.member_memory_auth",
        ),
        (),
    ),
    (
        "the short session list",
        ("kiro_crew.dashboard.slot_read_state", "kiro_crew.dashboard.short_list_store"),
        ("kiro_crew.history", "kiro_crew.members"),
    ),
    (
        "the first stage of a staged start",
        ("kiro_crew.dashboard.first_stage", "kiro_crew.staged_start"),
        ("kiro_crew.dashboard.server", "kiro_crew.dashboard.server_internal_paths"),
    ),
)

#: No answer above loads any of these.
_THE_REST_OF_THE_APPLICATION = (
    "kiro_crew.dashboard.handlers",
    "kiro_crew.dashboard.state",
    "kiro_crew.llm_helpers",
    "kiro_crew.acp.client",
    "kiro_crew.apps.backend",
    "kiro_crew.apps.manager",
    "kiro_crew.slack.handler",
    "kiro_crew.sandbox",
    "numpy",
)

#: Then the modules that restore a chat, and three questions asked of them while the rest
#: is not loaded. The answers are printed with the modules they left loaded.
_PROBE = """
import json, sys, types

steps = json.loads(sys.argv[1])
seen = {}
for name, modules in steps:
    for module in modules:
        __import__(module)
    seen[name] = sorted(sys.modules)

from kiro_crew.member_memory_auth import _gateway_spawned_app_backend

owner = _gateway_spawned_app_backend(1)
seen["who started this process"] = sorted(sys.modules)

from kiro_crew.dashboard import chat_persistence, responsive_chat, session_activity, slot_retention
from kiro_crew.slack.code_channels import binding
from kiro_crew.config import KiroCrewConfig

seen["a chat"] = sorted(sys.modules)
bound = slot_retention.crew_bound_on_disk("cli_nobody")
cfg = KiroCrewConfig.load()
answers = {
    "owner": owner,
    "bound": bound,
    "given": binding.live_config(types.SimpleNamespace(_cfg=cfg)) is cfg,
    "read": type(binding.live_config()).__name__,
}
seen["the questions"] = sorted(sys.modules)
import kiro_crew.dashboard.routes.system
seen["the restart's route"] = sorted(sys.modules)
print("MODULES " + json.dumps({"seen": seen, "answers": answers}))
"""


@pytest.fixture(scope="module")
def first_answers(tmp_path_factory: pytest.TempPathFactory) -> dict:
    home = tmp_path_factory.mktemp("first_answers")
    (home / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, json.dumps([step[:2] for step in _STEPS])],
        env=_child_env(home),
        cwd=str(home),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stdout.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    return json.loads(marked[-1][len(_MARK) :])


@pytest.mark.parametrize("step", _STEPS, ids=[step[0] for step in _STEPS])
def test_a_first_answer_does_not_load_the_rest(first_answers: dict, step) -> None:
    name, modules, also = step
    loaded = set(first_answers["seen"][name])
    assert set(modules) <= loaded
    assert sorted({*_THE_REST_OF_THE_APPLICATION, *also} & loaded) == []


def test_naming_the_app_behind_a_process_loads_no_app_registry(first_answers: dict) -> None:
    """A gateway that has started no app backend answers "none of mine" without it."""
    assert first_answers["answers"]["owner"] is None
    assert "kiro_crew.apps.backend" not in first_answers["seen"]["who started this process"]


def test_restoring_a_chat_loads_no_handler(first_answers: dict) -> None:
    loaded = set(first_answers["seen"]["a chat"])
    assert "kiro_crew.dashboard.chat_persistence" in loaded
    assert sorted({"kiro_crew.dashboard.handlers", "kiro_crew.work_ledger"} & loaded) == []


def test_what_a_restored_chat_asks_is_answered_without_the_handlers(first_answers: dict) -> None:
    """Whether a worker still holds its item, and the live config a Slack thread reads."""
    assert first_answers["answers"] == {
        "owner": None,
        "bound": False,
        "given": True,
        "read": "KiroCrewConfig",
    }
    loaded = set(first_answers["seen"]["the questions"])
    assert "kiro_crew.work_ledger" in loaded
    assert sorted({"kiro_crew.dashboard.handlers", "kiro_crew.slack.handler"} & loaded) == []


def test_what_a_restart_asks_is_loaded_with_its_route(first_answers: dict) -> None:
    """An installer may have removed the files by the time somebody restarts."""
    loaded = set(first_answers["seen"]["the restart's route"])
    assert "kiro_crew.dashboard.stop_report_hold" in loaded
