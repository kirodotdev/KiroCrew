"""The write tools give the same stores, answers and errors with the automation model on.

With ``routing.core`` on, ``cron_add``/``cron_update``/``cron_remove``,
``monitor_start``/``monitor_watch``/``monitor_stop``/``autonudge_stop``,
``register_hook`` and ``resource_subscribe`` go through
``automation_writes.route`` -> ``AutomationWrites`` -> the tool's own body. Each
scenario below runs once with the core off and once on, from the same clock and
id sequence, and the two runs must leave byte-identical store files and give
identical answers and errors. The model must also really be on the path when on.
"""

from __future__ import annotations

import itertools
import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import routing_core
from kiro_crew.automation_model import service as service_mod
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.testing.clock import ManualClock

_NOW = 1_800_000_000.0

#: The stores these tools write (a once-per-process milestone file is not theirs).
_STORES = {"crons.json", "hooks.json", "autonudge.json"}


def _set_mode(monkeypatch, core: str) -> None:
    routing = RoutingConfig(core=core)
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


def _clocked_modules() -> tuple:
    import kiro_crew.cron as cron_mod
    import kiro_crew.mcp_core as mcp_core_mod
    import kiro_crew.mcp_cron as mcp_cron_mod
    import kiro_crew.webhooks as webhooks_mod
    from kiro_crew.cron_service import claims, fields, model, schedule, store

    return (
        cron_mod,
        mcp_cron_mod,
        webhooks_mod,
        mcp_core_mod,
        claims,
        fields,
        model,
        schedule,
        store,
    )


_CLOCKED = _clocked_modules()


def _deterministic(monkeypatch) -> None:
    counter = itertools.count(1)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=next(counter) << 96))
    clock = ManualClock(start=_NOW)
    for module in _CLOCKED:
        clock.install(monkeypatch, module)


def _answer(call) -> str:
    try:
        return f"ok:{call()}"
    except Exception as exc:  # the error itself is part of the answer
        return f"raised:{type(exc).__name__}:{exc}"


def _files(home: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(home)): p.read_bytes()
        for p in sorted(home.rglob("*"))
        if p.is_file() and p.name in _STORES
    }


def _run_both(
    monkeypatch, tmp_path: Path, scenario
) -> dict[str, tuple[list[str], dict[str, bytes]]]:
    applied: dict[str, int] = {}
    original_apply = service_mod.AutomationWrites.apply
    out = {}
    for core in ("off", "on"):
        home = tmp_path / core
        home.mkdir()
        with monkeypatch.context() as m:
            m.setenv("KIROCREW_HOME", str(home))
            m.delenv("KIROCREW_CHANNEL_ID", raising=False)
            _set_mode(m, core)
            _deterministic(m)
            count = {"n": 0}

            def spy(self, request, _count=count):
                _count["n"] += 1
                return original_apply(self, request)

            m.setattr(service_mod.AutomationWrites, "apply", spy)
            answers = scenario()
            applied[core] = count["n"]
        out[core] = (answers, _files(home))
    assert applied["off"] == 0, "the model is off the path with the core off"
    assert applied["on"] > 0, "the model is on the path with the core on"
    return out


def test_cron_writes_leave_the_same_store_and_answers(monkeypatch, tmp_path, named_cron_caller):
    from kiro_crew.cron import CronService
    from kiro_crew.mcp_cron import _call_tool_locally

    def scenario() -> list[str]:
        answers = [
            _answer(
                lambda: _call_tool_locally("cron_add", {"name": "a", "message": "go", "every": 600})
            ),
            _answer(
                lambda: _call_tool_locally(
                    "cron_add", {"name": "b", "message": "x", "at": _NOW + 60}
                )
            ),
            _answer(
                lambda: _call_tool_locally(
                    "cron_add", {"name": "c", "message": "y", "cron_expr": "0 9 * * 1"}
                )
            ),
            _answer(
                lambda: _call_tool_locally("cron_add", {"name": "bad", "message": "y", "every": 5})
            ),
            _answer(
                lambda: _call_tool_locally("cron_add", {"name": "past", "message": "y", "at": 1.0})
            ),
        ]
        jobs = sorted(CronService(base_dir=Path(_home())).list_jobs(), key=lambda j: j.name)
        first = jobs[0].id
        answers += [
            _answer(lambda: _call_tool_locally("cron_update", {"job_id": first, "every": 1200})),
            _answer(
                lambda: _call_tool_locally("cron_update", {"job_id": "nope1234", "every": 1200})
            ),
            _answer(lambda: _call_tool_locally("cron_remove", {"job_id": jobs[1].id})),
            _answer(lambda: _call_tool_locally("cron_remove", {"job_id": "nope1234"})),
        ]
        return answers

    def _home() -> str:
        import os

        return os.environ["KIROCREW_HOME"]

    runs = _run_both(monkeypatch, tmp_path, scenario)
    assert runs["on"][0] == runs["off"][0]
    assert runs["on"][1] == runs["off"][1]
    assert any(name.endswith("crons.json") for name in runs["off"][1])
    assert sum("Added" in a for a in runs["off"][0]) >= 3, runs["off"][0]


def test_register_hook_leaves_the_same_hooks_file_and_answers(monkeypatch, tmp_path) -> None:
    from kiro_crew.mcp_tools import control

    def scenario() -> list[str]:
        with (
            patch.object(control.mcp_core, "sel", return_value=MagicMock()),
            patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            return [
                _answer(
                    lambda: control.register_hook(
                        "register_hook", {"hook_id": "ci:1", "context_summary": "wait"}
                    )
                ),
                _answer(
                    lambda: control.register_hook(
                        "register_hook", {"hook_id": "  ", "context_summary": "x"}
                    )
                ),
                _answer(
                    lambda: control.register_hook(
                        "register_hook", {"hook_id": "ci:1", "context_summary": "again"}
                    )
                ),
            ]

    runs = _run_both(monkeypatch, tmp_path, scenario)
    assert runs["on"] == runs["off"]
    assert any(name.endswith("hooks.json") for name in runs["off"][1])


_GATEWAY_TOOLS: list[tuple[str, str, dict[str, Any]]] = [
    ("control_parts.monitor", "monitor_start", {"message": "keep going", "interval_secs": 600}),
    ("control_parts.monitor", "monitor_start", {"message": "x", "idle_secs": 1}),
    (
        "control_parts.monitor",
        "monitor_watch",
        {"kind": "github_pull_request", "target": "o/r#1", "objective": "keep it green"},
    ),
    ("control_parts.monitor", "monitor_watch", {"kind": "github_pr", "target": "o/r#1"}),
    ("control_parts.monitor", "monitor_stop", {}),
    ("control_parts.monitor", "autonudge_stop", {}),
    ("resources", "resource_subscribe", {"server": "s", "uri": "x://y", "instruction": "i"}),
]


@pytest.mark.parametrize(("module", "tool", "args"), _GATEWAY_TOOLS, ids=lambda v: str(v)[:24])
def test_a_gateway_backed_tool_sends_the_same_request_and_answers_the_same(
    monkeypatch, tmp_path, module: str, tool: str, args: dict[str, Any]
) -> None:
    """These tools hand their write to the gateway, which owns the store, as a
    directive in their answer (monitor tools) or a request (resource_subscribe): the
    answer and anything posted must be the same in both modes."""
    import importlib

    from kiro_crew import mcp_core

    mod = importlib.import_module(f"kiro_crew.mcp_tools.{module}")
    posted: dict[str, list] = {}

    def scenario() -> list[str]:
        calls: list = []

        def fake_post(path, payload=None, *a, **kw):
            calls.append((path, json.dumps(payload, sort_keys=True, default=str)))
            return {"ok": True, "loop_id": "abc12345", "status": "ok", "result": "done"}

        with (
            patch.object(mcp_core, "_post", fake_post),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value="dashboard:s1"),
        ):
            answer = _answer(lambda: getattr(mod, tool)(tool, dict(args)))
        posted[routing_core.mode("automation")] = calls
        return [answer]

    runs = _run_both(monkeypatch, tmp_path, scenario)
    assert runs["on"] == runs["off"]
    assert posted["on"] == posted["off"]
